"""ffmpeg/ffprobe discovery and the two video operations the pipeline needs.

Cut strategy (research-verified): re-encode cuts (`-ss` before `-i` + libx264) for frame
accuracy — stream copy snaps to keyframes, which ruins short clips. Concat uses the concat
demuxer with `-c copy`, safe because every clip was re-encoded with identical settings here.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path


class FFmpegError(RuntimeError):
    """ffmpeg/ffprobe missing or an invocation failed."""


def _binary(env_var: str, name: str) -> str:
    override = os.environ.get(env_var)
    if override:
        if not Path(override).exists():
            raise FFmpegError(
                f"{name} not found at {env_var}={override} — install it (brew install ffmpeg) "
                f"or fix the override"
            )
        return override
    found = shutil.which(name)
    if not found:
        raise FFmpegError(f"{name} not found on PATH — install it (brew install ffmpeg)")
    return found


def ffmpeg_path() -> str:
    return _binary("HOOPCLIPS_FFMPEG", "ffmpeg")


def ffprobe_path() -> str:
    return _binary("HOOPCLIPS_FFPROBE", "ffprobe")


def _run(argv: list[str]) -> None:
    proc = subprocess.run(argv, capture_output=True, text=True)
    if proc.returncode != 0:
        tail = proc.stderr.strip().splitlines()[-3:]
        raise FFmpegError(f"{Path(argv[0]).name} failed: {' / '.join(tail)}")


def probe_duration(video: Path) -> float:
    proc = subprocess.run(
        [
            ffprobe_path(), "-v", "error",
            "-show_entries", "format=duration",
            "-of", "csv=p=0", str(video),
        ],
        capture_output=True, text=True,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise FFmpegError(f"could not probe duration of {video}: {proc.stderr.strip()[:200]}")
    return float(proc.stdout.strip())


def cut_clip(video: Path, start: float, duration: float, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    _run(
        [
            ffmpeg_path(),
            "-ss", f"{start:.3f}",
            "-i", str(video),
            "-t", f"{duration:.3f}",
            "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-movflags", "+faststart",
            "-loglevel", "error", "-y", str(out),
        ]
    )


def concat_clips(clips: list[Path], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    list_file = out.with_suffix(".concat.txt")
    list_file.write_text("".join(f"file '{c.resolve()}'\n" for c in clips))
    try:
        _run(
            [
                ffmpeg_path(),
                "-f", "concat", "-safe", "0",
                "-i", str(list_file),
                "-c", "copy",
                "-loglevel", "error", "-y", str(out),
            ]
        )
    finally:
        list_file.unlink(missing_ok=True)
