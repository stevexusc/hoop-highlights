"""Backend-neutral scoring for the frozen player-spotlight benchmark."""
from __future__ import annotations

import math
from typing import Any


class BenchmarkError(ValueError):
    """Fixture or prediction data cannot be scored."""


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(float(value) for value in values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * q
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def validate_fixture(fixture: object, *, require_frozen: bool = False) -> list[str]:
    if not isinstance(fixture, dict):
        raise BenchmarkError("fixture must be an object")
    if fixture.get("schema_version") != 1:
        raise BenchmarkError("fixture schema_version must be 1")
    clips = fixture.get("clips")
    if not isinstance(clips, list):
        raise BenchmarkError("fixture.clips must be a list")
    errors: list[str] = []
    target = int(fixture.get("target_clip_count", 50))
    if len(clips) != target:
        errors.append(f"fixture has {len(clips)}/{target} clips")
    games = {clip.get("game_id") for clip in clips if isinstance(clip, dict)}
    games.discard(None)
    if len(games) < 2:
        errors.append(f"fixture has {len(games)}/2 games")
    ids: set[str] = set()
    blind = 0
    required_difficulty = {
        "target_size", "court_position", "camera_movement", "blur", "lighting",
        "frame_edge", "same_uniform_crossing", "referee_overlap", "occlusion",
        "exit_reentry", "scorer_moment",
    }
    for number, clip in enumerate(clips, start=1):
        if not isinstance(clip, dict):
            errors.append(f"clip {number} is not an object")
            continue
        clip_id = str(clip.get("id") or "")
        if not clip_id or clip_id in ids:
            errors.append(f"clip {number} has missing/duplicate id")
        ids.add(clip_id)
        if clip.get("split") == "blind_holdout":
            blind += 1
        missing = required_difficulty - set((clip.get("difficulty") or {}).keys())
        if missing:
            errors.append(f"{clip_id or number} missing difficulty labels: {sorted(missing)}")
        if not clip.get("inclusion_reason"):
            errors.append(f"{clip_id or number} missing inclusion_reason")
        if not clip.get("annotations"):
            errors.append(f"{clip_id or number} missing annotations")
    if clips and blind / len(clips) < 0.25:
        errors.append(f"blind holdout is {blind}/{len(clips)}; need at least 25%")
    if require_frozen and fixture.get("status") != "frozen":
        errors.append("fixture status is not frozen")
    return errors


def _number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BenchmarkError(f"{field} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise BenchmarkError(f"{field} must be finite")
    return number


def score_predictions(
    predictions: object,
    *,
    marker_distance_in_target_heights: float = 0.5,
) -> dict[str, Any]:
    """Score backend results against frame annotations.

    A visible frame succeeds only when the marker is visible, remains on the intended
    identity, and its center is within 0.5 target heights of the annotated center.
    """
    if not isinstance(predictions, list) or not predictions:
        raise BenchmarkError("predictions must be a non-empty list")
    visible_frames = success_frames = 0
    switch_clips = catastrophic_clips = failed_clips = 0
    correction_counts: list[float] = []
    processing_times: list[float] = []
    setup_times: list[float] = []
    peak_memory: list[float] = []
    reacquisition_attempts = reacquisition_successes = 0
    reacquisition_delays: list[float] = []
    clean_installs: list[bool] = []

    for record in predictions:
        if not isinstance(record, dict) or not record.get("clip_id"):
            raise BenchmarkError("each prediction requires clip_id")
        status = record.get("status", "complete")
        if status != "complete":
            failed_clips += 1
        frames = record.get("frames", [])
        if not isinstance(frames, list):
            raise BenchmarkError(f"{record['clip_id']}.frames must be a list")
        clip_switched = bool(record.get("identity_switch", False))
        for frame in frames:
            if not isinstance(frame, dict) or not frame.get("target_visible", False):
                continue
            visible_frames += 1
            target_height = _number(frame.get("target_height"), "target_height")
            target_center = frame.get("target_center")
            marker_center = frame.get("marker_center")
            if target_height <= 0 or not isinstance(target_center, list) or len(target_center) != 2:
                raise BenchmarkError("visible frames need positive target_height and target_center")
            if not isinstance(marker_center, list) or len(marker_center) != 2:
                continue
            dx = _number(marker_center[0], "marker_center.x") - _number(target_center[0], "target_center.x")
            dy = _number(marker_center[1], "marker_center.y") - _number(target_center[1], "target_center.y")
            same_identity = bool(frame.get("same_identity", True))
            clip_switched = clip_switched or not same_identity
            if same_identity and math.hypot(dx, dy) / target_height <= marker_distance_in_target_heights:
                success_frames += 1
        switch_clips += int(clip_switched)
        spans = record.get("wrong_person_spans", [])
        if any(_number(span.get("end_s"), "end_s") - _number(span.get("start_s"), "start_s") > 0.5
               for span in spans if isinstance(span, dict)):
            catastrophic_clips += 1
        correction_counts.append(_number(record.get("corrections", 0), "corrections"))
        if record.get("processing_s") is not None:
            processing_times.append(_number(record["processing_s"], "processing_s"))
        if record.get("setup_s") is not None:
            setup_times.append(_number(record["setup_s"], "setup_s"))
        if record.get("peak_memory_mb") is not None:
            peak_memory.append(_number(record["peak_memory_mb"], "peak_memory_mb"))
        if record.get("reacquisition_attempted"):
            reacquisition_attempts += 1
            if record.get("reacquired"):
                reacquisition_successes += 1
                reacquisition_delays.append(_number(record.get("reacquisition_delay_s", 0), "reacquisition_delay_s"))
        if record.get("clean_install") is not None:
            clean_installs.append(bool(record["clean_install"]))

    clip_count = len(predictions)
    marker_success = success_frames / visible_frames if visible_frames else 0.0
    switch_rate = switch_clips / clip_count
    catastrophic_rate = catastrophic_clips / clip_count
    corrections_per_10 = sum(correction_counts) / clip_count * 10
    p95_processing = percentile(processing_times, 0.95)
    crash_rate = failed_clips / clip_count
    clean_install_success = bool(clean_installs) and all(clean_installs)
    gate = {
        "marker_success": marker_success >= 0.95,
        "identity_switch_clip_rate": switch_rate <= 0.02,
        "catastrophic_export_rate": catastrophic_rate <= 0.01,
        "corrections_per_10_clips": corrections_per_10 <= 1.0,
        "p95_processing_s": p95_processing is not None and p95_processing <= 10.0,
        "no_crash_or_oom": crash_rate == 0.0,
        "clean_install": clean_install_success,
    }
    return {
        "clips": clip_count,
        "visible_frames": visible_frames,
        "marker_success_rate": round(marker_success, 6),
        "identity_switch_clips": switch_clips,
        "identity_switch_clip_rate": round(switch_rate, 6),
        "catastrophic_exports": catastrophic_clips,
        "catastrophic_export_rate": round(catastrophic_rate, 6),
        "median_corrections_per_clip": percentile(correction_counts, 0.5),
        "corrections_per_10_clips": round(corrections_per_10, 3),
        "setup_s": {"median": percentile(setup_times, 0.5), "p95": percentile(setup_times, 0.95)},
        "processing_s": {"median": percentile(processing_times, 0.5), "p95": p95_processing},
        "peak_memory_mb": max(peak_memory) if peak_memory else None,
        "crash_or_oom_rate": round(crash_rate, 6),
        "reacquisition": {
            "attempts": reacquisition_attempts,
            "success_rate": reacquisition_successes / reacquisition_attempts if reacquisition_attempts else None,
            "delay_s_median": percentile(reacquisition_delays, 0.5),
            "delay_s_p95": percentile(reacquisition_delays, 0.95),
        },
        "selection_gate": gate,
        "passes_selection_gate": all(gate.values()),
    }
