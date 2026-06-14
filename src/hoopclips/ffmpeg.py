"""ffmpeg/ffprobe discovery and the two video operations the pipeline needs.

Cut strategy (research-verified): re-encode cuts (`-ss` before `-i` + libx264) for frame
accuracy — stream copy snaps to keyframes, which ruins short clips. Concat uses the concat
demuxer with `-c copy`, safe because every clip was re-encoded with identical settings here.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable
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


def _unreadable(video: Path, stderr: str) -> FFmpegError:
    """Plain-language error for a file ffprobe cannot make sense of."""
    detail = stderr.strip().splitlines()[-1][:160] if stderr.strip() else "no detail from ffprobe"
    return FFmpegError(
        f"could not read {video} — it does not look like a playable video file; "
        f"if it came from a phone or camera, copy it again and re-try "
        f"(detail: {detail})"
    )


def probe_stream_signature(video: Path) -> dict:
    """Encoding signature of the first video/audio stream — the parameters that decide
    whether several parts can be concatenated by stream copy (they must all match)."""
    proc = subprocess.run(
        [
            ffprobe_path(), "-v", "error",
            "-show_entries",
            "stream=codec_type,codec_name,width,height,pix_fmt,r_frame_rate,sample_rate,channels",
            "-of", "json", str(video),
        ],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise _unreadable(video, proc.stderr)
    try:
        streams = json.loads(proc.stdout).get("streams", [])
    except ValueError as exc:
        raise FFmpegError(f"unparseable ffprobe output for {video}") from exc
    video_sig: dict | None = None
    audio_sig: dict | None = None
    for stream in streams:
        if stream.get("codec_type") == "video" and video_sig is None:
            video_sig = {
                "codec": stream.get("codec_name"),
                "width": stream.get("width"), "height": stream.get("height"),
                "pix_fmt": stream.get("pix_fmt"), "fps": stream.get("r_frame_rate"),
            }
        elif stream.get("codec_type") == "audio" and audio_sig is None:
            audio_sig = {
                "codec": stream.get("codec_name"),
                "sample_rate": stream.get("sample_rate"),
                "channels": stream.get("channels"),
            }
    if video_sig is None:
        raise FFmpegError(f"no video stream in {video}")
    return {"video": video_sig, "audio": audio_sig}


def concat_reencode(parts: list[Path], out: Path) -> None:
    """Concat-filter fallback for parts whose encodings do not match: normalize every
    part to the first part's frame size/rate and re-encode once. Stream-copy concat
    would be invalid here, so one lossy generation is the price of a merge."""
    out.parent.mkdir(parents=True, exist_ok=True)
    first = probe_stream_signature(parts[0])
    width, height = first["video"]["width"], first["video"]["height"]
    fps = first["video"]["fps"] or "30"
    has_audio = first["audio"] is not None

    argv: list[str] = [ffmpeg_path()]
    filters: list[str] = []
    pads: list[str] = []
    for i, part in enumerate(parts):
        argv += ["-i", str(part)]
        filters.append(f"[{i}:v]scale={width}:{height},setsar=1,fps={fps}[v{i}]")
        pads.append(f"[v{i}]")
        if has_audio:
            filters.append(f"[{i}:a]aresample=44100,aformat=channel_layouts=stereo[a{i}]")
            pads.append(f"[a{i}]")
    filters.append(
        f"{''.join(pads)}concat=n={len(parts)}:v=1:a={1 if has_audio else 0}"
        f"[v]{'[a]' if has_audio else ''}"
    )
    argv += ["-filter_complex", ";".join(filters), "-map", "[v]"]
    if has_audio:
        argv += ["-map", "[a]", "-c:a", "aac"]
    argv += [
        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        "-loglevel", "error", "-y", str(out),
    ]
    _run(argv)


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
            # format=rgb24 → 8-bit PPM even from 10-bit sources (e.g. DJI yuv420p10le)
            "-vf", f"fps={1.0 / gap:g},scale={width}:-2,format=rgb24",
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


def save_frame(video: Path, t: float, width: int, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    _run(
        [
            ffmpeg_path(),
            "-ss", f"{t:.3f}", "-i", str(video),
            "-frames:v", "1", "-vf", f"scale={width}:-2,format=rgb24",
            "-loglevel", "error", "-y", str(out),
        ]
    )


def save_frame_crop(video: Path, t: float, x: int, y: int, w: int, h: int, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    _run(
        [
            ffmpeg_path(),
            "-ss", f"{t:.3f}", "-i", str(video),
            "-frames:v", "1", "-vf", f"crop={w}:{h}:{x}:{y},format=rgb24",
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


def concat_clips(clips: list[Path], out: Path,
                 progress_cb: Callable[[int], None] | None = None) -> None:
    """Concat `clips` into `out` by stream copy. `progress_cb`, if given, is called with
    ffmpeg's cumulative ``out_time_us`` (microseconds written so far) parsed from the
    ``-progress pipe:1`` stream — observational only, it never affects the output."""
    out.parent.mkdir(parents=True, exist_ok=True)
    list_file = out.with_suffix(".concat.txt")
    list_file.write_text("".join(f"file '{c.resolve()}'\n" for c in clips))
    argv = [
        ffmpeg_path(),
        "-f", "concat", "-safe", "0",
        "-i", str(list_file),
        "-c", "copy",
        "-progress", "pipe:1", "-nostats",
        "-loglevel", "error", "-y", str(out),
    ]
    report = progress_cb or (lambda *_: None)
    stderr_file = tempfile.TemporaryFile()
    try:
        # stderr to a temp file, not a pipe: we stream stdout (progress lines) in the loop
        # below, so a full stderr pipe would deadlock ffmpeg (same hazard as the PPM scans).
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=stderr_file, text=True)
        # ffmpeg writes "out_time_us=<n>" lines to pipe:1 as it muxes; parse them as they
        # arrive so the caller can report progress. Errors still go to stderr (the file).
        for line in proc.stdout:
            key, _, value = line.strip().partition("=")
            if key == "out_time_us":
                try:
                    report(int(value))
                except ValueError:
                    pass  # ffmpeg emits "N/A" before the first packet — ignore
        proc.stdout.close()
        proc.wait()
        if proc.returncode != 0:
            stderr_file.seek(0)
            stderr = stderr_file.read().decode(errors="replace")
            tail = stderr.strip().splitlines()[-3:]
            raise FFmpegError(f"ffmpeg failed: {' / '.join(tail)}")
    finally:
        stderr_file.close()
        list_file.unlink(missing_ok=True)
