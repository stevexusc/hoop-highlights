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


def probe_dimensions(video: Path) -> tuple[int, int]:
    proc = subprocess.run(
        [
            ffprobe_path(), "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height",
            "-of", "csv=p=0", str(video),
        ],
        capture_output=True, text=True,
    )
    parts = proc.stdout.strip().split(",")
    if proc.returncode != 0 or len(parts) != 2:
        raise FFmpegError(f"could not probe dimensions of {video}: {proc.stderr.strip()[:200]}")
    return int(parts[0]), int(parts[1])


def extract_frame(video: Path, t: float, width: int) -> tuple[int, int, bytes]:
    """Decode the single frame at `t`, scaled to `width`, as raw RGB bytes (via PPM)."""
    proc = subprocess.run(
        [
            ffmpeg_path(),
            "-ss", f"{t:.3f}", "-i", str(video),
            "-frames:v", "1", "-vf", f"scale={width}:-2",
            "-f", "image2pipe", "-c:v", "ppm",
            "-loglevel", "error", "-",
        ],
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise FFmpegError(f"could not extract a frame at t={t:.2f}s from {video}")
    w, h, raw, _ = _parse_ppm(proc.stdout)
    return w, h, raw


def extract_frame_pair(video: Path, t: float, gap: float, width: int) -> list[tuple[int, int, bytes]]:
    """Decode the frames at `t` and `t+gap` in ONE ffmpeg invocation (two PPMs, one pipe).

    Frame differencing needs pairs; per-frame seeks dominated players/rank wall time, so
    pairs are resampled from a single decode window instead (`fps=1/gap`).
    """
    proc = subprocess.run(
        [
            ffmpeg_path(),
            "-ss", f"{t:.3f}", "-t", f"{gap * 1.5 + 0.2:.3f}",
            "-i", str(video),
            "-vf", f"fps={1.0 / gap:g},scale={width}:-2",
            "-frames:v", "2",
            "-f", "image2pipe", "-c:v", "ppm",
            "-loglevel", "error", "-",
        ],
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise FFmpegError(f"could not extract a frame pair at t={t:.2f}s from {video}")
    first_w, first_h, first_raw, pos = _parse_ppm(proc.stdout)
    second_w, second_h, second_raw, _ = _parse_ppm(proc.stdout, pos)
    if (second_w, second_h) != (first_w, first_h):
        raise FFmpegError(f"frame pair at t={t:.2f}s has mismatched dimensions")
    return [(first_w, first_h, first_raw), (second_w, second_h, second_raw)]


def _parse_ppm(data: bytes, pos: int = 0) -> tuple[int, int, bytes, int]:
    """Parse one binary PPM starting at `pos`; returns (w, h, rgb, next offset)."""
    tokens: list[bytes] = []
    while len(tokens) < 4 and pos < len(data):
        while pos < len(data) and data[pos:pos + 1].isspace():
            pos += 1
        if data[pos:pos + 1] == b"#":
            while pos < len(data) and data[pos] != 0x0A:
                pos += 1
            continue
        token_start = pos
        while pos < len(data) and not data[pos:pos + 1].isspace():
            pos += 1
        tokens.append(data[token_start:pos])
    pos += 1  # the single whitespace byte after maxval
    if len(tokens) < 4 or tokens[0] != b"P6" or tokens[3] != b"255":
        raise FFmpegError("unexpected frame format from ffmpeg (not 8-bit binary PPM)")
    width, height = int(tokens[1]), int(tokens[2])
    end = pos + width * height * 3
    raw = data[pos:end]
    if len(raw) < width * height * 3:
        raise FFmpegError("truncated PPM frame data from ffmpeg")
    return width, height, raw, end


def save_frame_crop(video: Path, t: float, x: int, y: int, w: int, h: int, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    _run(
        [
            ffmpeg_path(),
            "-ss", f"{t:.3f}", "-i", str(video),
            "-frames:v", "1", "-vf", f"crop={w}:{h}:{x}:{y}",
            "-loglevel", "error", "-y", str(out),
        ]
    )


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
