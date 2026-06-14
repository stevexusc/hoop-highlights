"""Multi-file source handling: phone-split recordings become one working video.

Real phones split long recordings at ~4 GB / 30 min, so a full game arrives as 3–4
sequential files. resolve() turns the CLI's --video list into the single file every
downstream stage consumes: one path passes through untouched (the existing behavior);
several paths are concatenated, in the order given, into <workdir>/merged.mp4 —
losslessly (concat demuxer, stream copy) when every part's encoding matches (the
phone-split case, verified with ffprobe), else re-encoded once with a warning.

A manifest (<workdir>/merged.json) keyed by each part's path+size+mtime makes the merge
idempotent: re-runs return the existing merged.mp4 without rewriting it, so its own
size+mtime stay stable and any downstream caches (also keyed on size+mtime) survive
across runs.

The disk-space preflight (doctor.check_free_space) is wired here: before a merge
begins, check that there is room for the merged output.
"""
from __future__ import annotations

import json
from pathlib import Path

from hoopclips import doctor, ffmpeg

MERGED_NAME = "merged.mp4"
MANIFEST_NAME = "merged.json"


class SourceError(ValueError):
    """Bad multi-file input: a missing part, or parts that cannot be merged."""


def resolve(videos: list[Path], workdir: Path) -> Path:
    """Collapse the --video list to the single video the pipeline runs on."""
    videos = [Path(v) for v in videos]
    if len(videos) == 1:
        return videos[0]

    for part in videos:
        if not part.exists():
            raise SourceError(f"video part not found: {part}")
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    merged = workdir / MERGED_NAME
    manifest_path = workdir / MANIFEST_NAME

    parts_signature = [
        {
            "path": str(part.resolve()),
            "size": part.stat().st_size,
            "mtime_ns": part.stat().st_mtime_ns,
        }
        for part in videos
    ]
    manifest = _load_manifest(manifest_path)
    if merged.exists() and manifest and manifest.get("parts") == parts_signature:
        print(f"reusing merged video {merged} ({len(videos)} parts unchanged)")
        return merged

    # preflight: refuse before encoding when the disk is nearly full
    total_parts_size = sum(part.stat().st_size for part in videos)
    try:
        doctor.check_free_space(workdir, total_parts_size, "merge")
    except doctor.DiskSpaceError as exc:
        raise SourceError(str(exc)) from exc

    try:
        signatures = [ffmpeg.probe_stream_signature(part) for part in videos]
    except ffmpeg.FFmpegError as exc:
        raise SourceError(str(exc)) from exc
    with_audio = sum(1 for s in signatures if s["audio"] is not None)
    if 0 < with_audio < len(signatures):
        raise SourceError(
            "cannot merge: some parts have an audio stream and some do not — "
            "check that the files belong to the same recording"
        )

    mode = "copy" if all(s == signatures[0] for s in signatures[1:]) else "reencode"
    try:
        if mode == "copy":
            print(f"merging {len(videos)} parts losslessly (stream copy) → {merged}")
            ffmpeg.concat_clips(videos, merged)
        else:
            first = signatures[0]["video"]
            print(
                "warning: parts have mismatched encodings — re-encoding to merge "
                f"(normalizing to {first['width']}x{first['height']} @ {first['fps']})"
            )
            ffmpeg.concat_reencode(videos, merged)
        duration = ffmpeg.probe_duration(merged)
    except ffmpeg.FFmpegError as exc:
        raise SourceError(str(exc)) from exc

    manifest_path.write_text(
        json.dumps(
            {"version": 1, "mode": mode, "duration_s": round(duration, 3),
             "parts": parts_signature},
            indent=2,
        )
        + "\n"
    )
    print(f"merged {len(videos)} parts → {merged} ({duration:.1f} s total)")
    return merged


def _load_manifest(path: Path) -> dict | None:
    try:
        manifest = json.loads(path.read_text())
        return manifest if isinstance(manifest, dict) else None
    except (OSError, ValueError):
        return None
