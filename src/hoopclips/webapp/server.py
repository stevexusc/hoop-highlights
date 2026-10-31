"""Stdlib http.server backend for the hoopclips web UI.

Single user, localhost only. No third-party runtime dependency: it parses the one
multipart upload by hand (the stdlib ``cgi`` helper is gone in 3.13+), drives the
existing :mod:`hoopclips.pipeline` functions, and serves the workdir's clip MP4s with
HTTP range support so the browser ``<video>`` element can seek.

Routes
------
GET  /                 the single page (``index.html`` next to this module)
GET  /api/state        JSON snapshot of the workdir pipeline state
POST /api/upload       multipart: one ``video`` or ordered ``video_0``, ``video_1`` files
                       (+ optional ``timestamps`` text or
                       ``timestamps_file``) → detect + cut, returns state
POST /api/autolabel    multipart: one or more ordered video files + ``rim`` ``x,y,w,h``
                       box → rim detector
                       (no verify pass) detect + cut, returns state
POST /api/primary-player JSON ``{"name":"Ava"}`` → configure the p00 project alias
POST /api/target-highlight JSON ``{"player":"p01", "shots":[1], "assists":[2], "none":[3]}``
                       → persist the reviewed #15 action independently from scorer
POST /api/confirm      JSON ``{"keep":"1,3", "unavailable":"2",
                       "scorer_overrides":{"1":"p02"}}`` → route clips and persist
                       deliberate human scorer corrections, returns state
POST /api/reel-order   JSON ``{"indices":[3,1,2]}`` → persist confirmed-clip order
POST /api/assemble     JSON ``{"player":"all"|"p00"}`` → full or player-filtered reel
POST /api/reset        JSON ``{"scope": "results"|"full"}`` → clear workdir; ``full`` also
                       removes the uploaded video. Returns the (now-empty) state snapshot.
GET  /media/<rel>      serve a file under the workdir (clips, thumbnails) with ranges
GET  /reel             serve the assembled ``reel.mp4``

The handler holds a single :class:`AppState` (the active workdir + source video path);
it is intentionally single-session — the design center is one local user reviewing one
game at a time, mirroring the CLI's one-workdir model.
"""
from __future__ import annotations

import contextlib
import csv
import io
import json
import math
import os
import re
import shutil
import threading
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from hoopclips import (
    __version__, annotations, doctor, ffmpeg, manual_benchmarks, pipeline, player_identity,
    players, source,
)
from hoopclips.detectors import DetectorError
from hoopclips.detectors.rim import parse_rim_spec
from hoopclips.events import load_events

HERE = Path(__file__).resolve().parent
INDEX_HTML = HERE / "index.html"

# An absurd-value guard, not a memory limit: uploads stream to disk in bounded chunks, so
# RAM is no longer the constraint — the real ceiling is free disk (see the disk preflight
# in the upload handlers). This only rejects a wildly oversized Content-Length up front.
MAX_UPLOAD_BYTES = 64 * 1024 * 1024 * 1024  # 64 GiB
_VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}
_MIN_AUTO_RIM_WIDTH_RATIO = 0.05
# The user-reviewed screenshot tightly encloses the rim plus net at roughly 2:1.
# Manually adjusted boxes bypass normalization and remain exactly authoritative.
_AUTO_HOOP_ASPECT = 2.0


class WebError(Exception):
    """A request-level error carrying an HTTP status and a user-facing message."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass
class AppState:
    """The one active game session. Guarded by ``lock`` because the threading server
    runs pipeline stages (slow) while media GETs (fast) may arrive concurrently."""

    workdir: Path
    video: Path | None = None
    player_profile: Path | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)

    # Single background-job progress record. The three video routes start a job, hand the
    # heavy pipeline work to a daemon worker thread, and the client polls GET /api/progress.
    # Every mutator below takes ``lock`` only briefly — the heavy ffmpeg work runs OUTSIDE
    # any held lock, so a poll never blocks on the pipeline.
    job: str | None = None
    phase: str = ""
    percent: int = 0
    done: bool = False
    error: str | None = None
    result_snapshot: dict | None = None

    def start_job(self, name: str) -> None:
        """Begin a job named *name*, or raise 409 if one is already running.

        Resets the progress record. A job is "running" while ``job`` is set and not yet
        ``done``; a finished job (done=True) does not block the next one.
        """
        with self.lock:
            if self.job is not None and not self.done:
                raise WebError(HTTPStatus.CONFLICT, "a job is already running")
            self.job = name
            self.phase = ""
            self.percent = 0
            self.done = False
            self.error = None
            self.result_snapshot = None

    def set_progress(self, phase: str, fraction: float) -> None:
        """Record the current phase + percentage (fraction clamped to [0,1])."""
        with self.lock:
            self.phase = phase
            self.percent = int(max(0.0, min(1.0, fraction)) * 100)

    def finish_job(self, error: str | None = None, snapshot: dict | None = None) -> None:
        """Mark the running job complete, carrying either an error or a result snapshot."""
        with self.lock:
            self.done = True
            self.error = error
            self.result_snapshot = snapshot

    def progress_view(self) -> dict:
        """A JSON-safe view of the progress record for GET /api/progress."""
        with self.lock:
            return {
                "running": self.job is not None and not self.done,
                "job": self.job,
                "phase": self.phase,
                "percent": self.percent,
                "done": self.done,
                "error": self.error,
                "snapshot": self.result_snapshot,
            }

    def snapshot(self) -> dict:
        """A JSON-safe view of the current pipeline state, read off the workdir."""
        wd = self.workdir
        ranking: dict[int, dict] = {}
        ranking_path = wd / "ranking.json"
        if ranking_path.exists():
            ranking = {e["index"]: e for e in json.loads(ranking_path.read_text())["events"]}

        annotation_state = annotations.load_state(wd)
        imported = pipeline.imported_scorers(wd)
        player_matches: dict[int, dict] = {}
        matches_path = wd / player_identity.MATCH_FILENAME
        if matches_path.exists():
            try:
                payload = json.loads(matches_path.read_text())
                player_matches = {
                    int(match["index"]): match
                    for match in payload.get("clips", [])
                    if isinstance(match, dict) and "index" in match
                }
            except (OSError, ValueError, TypeError):
                player_matches = {}

        clips = [
            _clip_entry(
                p, "review", ranking, annotation_state, imported, player_matches
            )
            for p in sorted((wd / "review").glob("clip_*.mp4"))
        ]
        confirmed = [
            _clip_entry(
                p, "confirmed", ranking, annotation_state, imported, player_matches
            )
            for p in pipeline.confirmed_clips_in_reel_order(wd)
        ]
        unavailable = [
            _clip_entry(
                p, "unavailable", ranking, annotation_state, imported, player_matches
            )
            for p in sorted((wd / "unavailable").glob("clip_*.mp4"))
        ]
        reel = wd / "reel.mp4"
        try:
            metadata = {c["name"]: c for c in json.loads((wd / "clips.json").read_text())["clips"]}
        except (OSError, ValueError, KeyError, TypeError):
            metadata = {}
        for entry in clips + confirmed + unavailable:
            info = metadata.get(entry["name"], {})
            for key in ("verification_status", "crossing_t", "anchor_t", "boundary_truncated"):
                if key in info:
                    entry[key] = info[key]
        return {
            "version": __version__,
            "workdir": str(wd),
            "video": self.video.name if self.video else None,
            "primary_player": annotation_state["primary_player"],
            "clips": clips,
            "confirmed": confirmed,
            "unavailable": unavailable,
            "reel": "/reel" if reel.exists() else None,
        }


def _clip_index(name: str) -> int:
    return int(name.split("_")[1])


def _clip_entry(
    path: Path,
    where: str,
    ranking: dict[int, dict],
    annotation_state: dict | None = None,
    imported_scorers: dict[int, str] | None = None,
    player_matches: dict[int, dict] | None = None,
) -> dict:
    index = _clip_index(path.name)
    entry = {
        "index": index,
        "name": path.name,
        "src": f"/media/{where}/{path.name}",
    }
    rank = ranking.get(index)
    if rank:
        entry["verdict"] = rank["verdict"]
        entry["score"] = rank["score"]
    state = annotation_state or annotations.default_state()
    entry["scorer"] = annotations.resolve_scorer(
        state,
        index,
        imported_player=(imported_scorers or {}).get(index, ""),
    )
    entry["target_presence"] = state.get("target_presence", {}).get(str(index))
    entry["target_highlight"] = state.get("target_highlights", {}).get(str(index))
    entry["spotlight"] = state.get("spotlights", {}).get(str(index))
    entry["review_decision"] = state.get("shot_reviews", {}).get(str(index), {}).get("decision")
    match = (player_matches or {}).get(index)
    time_match = re.search(r"_t([0-9]+(?:\.[0-9]+)?)\.mp4$", path.name)
    clip_time = float(time_match.group(1)) if time_match else None
    match_time = match.get("event_time") if isinstance(match, dict) else None
    # Clip indices can shift after new detections are inserted. Never attach an old
    # red-box suggestion to a different play merely because its former index was reused.
    same_event = (
        clip_time is None
        or match_time is None
        or abs(float(match_time) - clip_time) <= 0.11
    )
    if match and same_event:
        tagged = str(match.get("tagged") or "")
        entry["player_match"] = {
            "verdict": str(match.get("verdict") or "needs_review"),
            "margin": float(match.get("margin") or 0.0),
            "tagged": f"/media/{tagged}" if tagged else None,
        }
    return entry


# ---------------------------------------------------------------------------
# Multipart parsing (minimal, stdlib-only)
# ---------------------------------------------------------------------------

def _multipart_boundary(content_type: str) -> bytes:
    """Extract the boundary token from a ``multipart/form-data`` content-type header.

    Raises ``WebError(400)`` if the type is not multipart or the boundary is absent.
    """
    if "multipart/form-data" not in content_type:
        raise WebError(HTTPStatus.BAD_REQUEST, "expected a multipart/form-data body")
    match = re.search(r"boundary=([^;]+)", content_type)
    if not match:
        raise WebError(HTTPStatus.BAD_REQUEST, "multipart body has no boundary")
    boundary = match.group(1).strip().strip('"')
    if not boundary:
        raise WebError(HTTPStatus.BAD_REQUEST, "multipart body has no boundary")
    return boundary.encode("latin-1")


def _stream_multipart(
    rfile,
    content_type: str,
    content_length: int,
    dest_dir: Path,
    *,
    file_field: str = "video",
    chunk_size: int = 65536,
    max_field_bytes: int = 16 * 1024 * 1024,
) -> dict[str, dict]:
    """Stream a ``multipart/form-data`` body, writing the file part straight to disk.

    The whole point: never hold more than ~``chunk_size`` plus one in-memory text field
    in RAM. The ``file_field`` part, or numbered fields such as ``video_0`` and
    ``video_1``, are streamed in bounded chunks to ``.part`` temp files in *dest_dir*
    and renamed into place on completion; every other (text) field is accumulated in
    memory, capped at ``max_field_bytes``.

    Returns ``{field_name: part}`` where a text part is
    ``{"filename": str|None, "content": bytes}`` and the streamed file part is
    ``{"filename": str, "path": Path}`` (no ``content`` key — it never enters RAM).

    The reader consumes EXACTLY *content_length* bytes from *rfile* and never over-reads.
    The part delimiter (``\\r\\n--boundary``) may straddle two chunk reads, so the scanner
    retains a tail of pending output bytes until it can prove they are not the start of a
    delimiter.
    """
    boundary = _multipart_boundary(content_type)
    delimiter = b"--" + boundary
    # The body separator before each part (and the closing one) is CRLF + delimiter.
    # The opening delimiter, however, sits at the very start (after an optional preamble)
    # with no leading CRLF, so we scan for the bare delimiter first then for crlf_delim.
    crlf_delim = b"\r\n" + delimiter
    # Bytes we must keep un-emitted while a delimiter could still be forming. We compare
    # against crlf_delim (the longest sentinel), so retain that many bytes minus one,
    # plus slack for the trailing "--" / "\r\n" that follows a delimiter.
    tail_keep = len(crlf_delim) + 6

    reader = _BoundedReader(rfile, content_length, chunk_size)
    scanner = _MultipartScanner(reader, delimiter, crlf_delim)

    parts: dict[str, dict] = {}
    # Streamed file parts keep their ``.part`` path until the WHOLE body parses cleanly,
    # so a truncated/malformed upload never leaves a complete-looking final video behind.
    temp_files: list[Path] = []
    try:
        scanner.skip_to_first_delimiter()
        while True:
            if scanner.at_end_of_body():
                break
            headers = scanner.read_part_headers()
            name, filename = _part_disposition(headers)
            is_numbered_file = bool(
                name and re.fullmatch(rf"{re.escape(file_field)}_\d+", name)
            )
            if (
                name is not None
                and filename is not None
                and (name == file_field or is_numbered_file)
            ):
                stored_name = (
                    filename if name == file_field else f"{name}_{_safe_name(filename)}"
                )
                part = _stream_file_part(
                    scanner, dest_dir, filename, tail_keep, stored_name=stored_name
                )
                temp_files.append(part["path"])
            else:
                part = _read_text_part(scanner, filename, max_field_bytes, tail_keep)
            if name is not None:
                parts[name] = part
    except BaseException:
        # Any failure (truncation, malformed headers, field cap, write error) must leave
        # no partial output — sweep every ``.part`` written so far before propagating.
        for temp_path in temp_files:
            with contextlib.suppress(OSError):
                temp_path.unlink(missing_ok=True)
        raise

    # Parse succeeded: atomically promote each streamed file to its final name.
    for part in parts.values():
        temp_path = part.get("path")
        if temp_path is None:
            continue
        final_path = dest_dir / part.pop("stored_name", _safe_name(part["filename"]))
        temp_path.replace(final_path)
        part["path"] = final_path
    return parts


def _part_disposition(headers: bytes) -> tuple[str | None, str | None]:
    """Pull ``name`` and optional ``filename`` out of a part's header block."""
    disposition = ""
    for raw_line in headers.split(b"\r\n"):
        line = raw_line.decode("latin-1", "replace")
        if line.lower().startswith("content-disposition:"):
            disposition = line
            break
    name_match = re.search(r'name="([^"]*)"', disposition)
    file_match = re.search(r'filename="([^"]*)"', disposition)
    return (
        name_match.group(1) if name_match else None,
        file_match.group(1) if file_match else None,
    )


def _stream_file_part(
    scanner: "_MultipartScanner",
    dest_dir: Path,
    filename: str,
    tail_keep: int,
    *,
    stored_name: str | None = None,
) -> dict:
    """Stream one part's body to a ``dest_dir/<safe>.part`` temp file.

    Returns the original ``filename``, safe final ``stored_name``, and temporary
    ``path``. :func:`_stream_multipart` renames it only after the whole body has parsed
    cleanly. A mid-stream write failure unlinks the temp file before re-raising, so no
    orphaned ``.part`` survives.
    """
    safe = _safe_name(stored_name or filename)
    temp_path = dest_dir / (safe + ".part")
    try:
        with temp_path.open("wb") as handle:
            for piece in scanner.iter_part_body(tail_keep):
                handle.write(piece)
    except BaseException:
        with contextlib.suppress(OSError):
            temp_path.unlink(missing_ok=True)
        raise
    return {"filename": filename, "stored_name": safe, "path": temp_path}


def _read_text_part(
    scanner: "_MultipartScanner",
    filename: str | None,
    max_field_bytes: int,
    tail_keep: int,
) -> dict:
    """Accumulate one part's body in memory, capped at *max_field_bytes*."""
    chunks: list[bytes] = []
    total = 0
    for piece in scanner.iter_part_body(tail_keep):
        total += len(piece)
        if total > max_field_bytes:
            raise WebError(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                "form field exceeds the in-memory size limit",
            )
        chunks.append(piece)
    return {"filename": filename, "content": b"".join(chunks)}


class _BoundedReader:
    """Reads at most *content_length* bytes from *rfile* in *chunk_size* blocks."""

    def __init__(self, rfile, content_length: int, chunk_size: int):
        self._rfile = rfile
        self._remaining = max(0, int(content_length))
        self._chunk_size = max(1, int(chunk_size))

    def read_chunk(self) -> bytes:
        """Next chunk of body bytes, or ``b""`` when the declared length is exhausted."""
        if self._remaining <= 0:
            return b""
        want = min(self._chunk_size, self._remaining)
        data = self._rfile.read(want)
        if not data:
            self._remaining = 0
            return b""
        self._remaining -= len(data)
        return data


class _MultipartScanner:
    """A small streaming scanner over a :class:`_BoundedReader`.

    Holds a sliding ``buffer``; pulls more bytes on demand. ``delimiter`` is the bare
    ``--boundary`` (used to locate the opening delimiter) and ``crlf_delim`` is
    ``\\r\\n--boundary`` (the separator that precedes every subsequent part / the close).
    """

    def __init__(self, reader: _BoundedReader, delimiter: bytes, crlf_delim: bytes):
        self._reader = reader
        self._delimiter = delimiter
        self._crlf_delim = crlf_delim
        self._buffer = b""
        self._eof = False

    def _fill(self) -> bool:
        """Pull one more chunk into the buffer. Returns False at end of input."""
        if self._eof:
            return False
        chunk = self._reader.read_chunk()
        if not chunk:
            self._eof = True
            return False
        self._buffer += chunk
        return True

    def _need(self, target: bytes) -> int:
        """Index of *target* in the buffer, growing the buffer until found or EOF."""
        while True:
            idx = self._buffer.find(target)
            if idx != -1:
                return idx
            if not self._fill():
                return -1

    def skip_to_first_delimiter(self) -> None:
        """Discard the preamble up to and including the first ``--boundary``."""
        idx = self._need(self._delimiter)
        if idx == -1:
            raise WebError(HTTPStatus.BAD_REQUEST, "malformed multipart: no boundary found")
        self._buffer = self._buffer[idx + len(self._delimiter):]

    def at_end_of_body(self) -> bool:
        """True if the bytes after the just-consumed delimiter mark the body end (``--``)."""
        while len(self._buffer) < 2 and self._fill():
            pass
        return self._buffer[:2] == b"--"

    def read_part_headers(self) -> bytes:
        """Consume the CRLF after a delimiter and return the part's header block."""
        # A delimiter is followed by CRLF, then headers, then a blank line (CRLF CRLF).
        idx = self._need(b"\r\n\r\n")
        if idx == -1:
            raise WebError(HTTPStatus.BAD_REQUEST, "malformed multipart: unterminated headers")
        block = self._buffer[:idx]
        self._buffer = self._buffer[idx + 4:]
        # Strip the leading CRLF that follows the delimiter line itself.
        if block.startswith(b"\r\n"):
            block = block[2:]
        return block

    def iter_part_body(self, tail_keep: int):
        """Yield this part's body bytes up to (not including) the next ``\\r\\n--boundary``.

        The delimiter can span chunk reads, so we never emit the trailing *tail_keep*
        bytes of the buffer until we have either found the delimiter or proven those
        bytes cannot be its prefix. On return, the scanner's buffer is positioned just
        past the matched ``crlf_delim`` (ready for ``at_end_of_body``/``read_part_headers``).
        """
        while True:
            idx = self._buffer.find(self._crlf_delim)
            if idx != -1:
                # Found the boundary: emit body before it, drop the delimiter itself.
                if idx:
                    yield self._buffer[:idx]
                self._buffer = self._buffer[idx + len(self._crlf_delim):]
                return
            if self._eof and not self._fill():
                # No more input and no delimiter: emit whatever remains (defensive;
                # a well-formed body always ends with the closing delimiter).
                if self._buffer:
                    yield self._buffer
                    self._buffer = b""
                return
            # Delimiter not yet present. Emit everything except a retained tail that
            # could be the start of a forming "\r\n--boundary", then read more.
            if len(self._buffer) > tail_keep:
                emit = self._buffer[:-tail_keep]
                self._buffer = self._buffer[-tail_keep:]
                if emit:
                    yield emit
            # Pull more input; EOF (if reached) is handled at the top of the loop.
            self._fill()


def _safe_name(filename: str) -> str:
    """Reduce an uploaded filename to a safe basename (no path traversal)."""
    base = Path(filename).name
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base).strip("._") or "upload"
    return cleaned


# ---------------------------------------------------------------------------
# Pipeline orchestration (the work the UI buttons trigger)
# ---------------------------------------------------------------------------

def _validate_video_part(video_part: dict | None) -> Path:
    """Request-thread validation: the upload must carry a video of a supported type.

    Runs synchronously (before the worker is spawned) so a bad/missing video file still
    yields an immediate 4xx. Returns the on-disk path _stream_multipart already wrote.
    """
    if not video_part or not video_part.get("filename"):
        raise WebError(HTTPStatus.BAD_REQUEST, "no video file in the upload")
    suffix = Path(video_part["filename"]).suffix.lower()
    if suffix and suffix not in _VIDEO_SUFFIXES:
        raise WebError(HTTPStatus.BAD_REQUEST, f"unsupported video type {suffix!r}")
    return video_part["path"]


def _validate_video_parts(parts: dict[str, dict]) -> list[Path]:
    """Validate and return all uploaded videos in the browser's explicit order."""
    numbered: list[tuple[int, dict]] = []
    for name, part in parts.items():
        match = re.fullmatch(r"video_(\d+)", name)
        if match:
            numbered.append((int(match.group(1)), part))
    if numbered:
        numbered.sort(key=lambda item: item[0])
        return [_validate_video_part(part) for _, part in numbered]
    return [_validate_video_part(parts.get("video"))]


def _normalize_auto_rim_spec(
    spec: str, dims: tuple[int, int]
) -> tuple[int, int, int, int]:
    """Expand a browser-inferred fragment to a minimum whole-hoop region.

    Auto-detection can lock onto the rim's left mounting tab. Keep its left edge and
    bottom (the pass-through gate's rim plane), expanding right and upward. Explicitly
    adjusted boxes bypass this helper, so the user's geometry remains authoritative.
    """
    x, y, w, h = parse_rim_spec(spec)
    frame_w, frame_h = dims
    width = min(frame_w, max(w, round(frame_w * _MIN_AUTO_RIM_WIDTH_RATIO)))
    height = min(frame_h, max(
        h,
        math.ceil(width / _AUTO_HOOP_ASPECT),
    ))
    left = min(max(0, x), frame_w - width)
    bottom = min(frame_h, max(0, y + h))
    top = min(max(0, bottom - height), frame_h - height)
    return left, top, width, height


def _rim_specs_for_videos(
    parts: dict[str, dict], video_paths: list[Path]
) -> list:
    """Read one rim box per uploaded video, preserving legacy single-box uploads."""
    numbered = any(f"rim_{index}" in parts for index in range(len(video_paths)))
    specs: list[str] = []
    for index, video_path in enumerate(video_paths):
        field = f"rim_{index}" if numbered else "rim"
        rim_part = parts.get(field)
        if not rim_part or not rim_part.get("content", b"").strip():
            raise WebError(
                HTTPStatus.BAD_REQUEST,
                f"no rim box for video part {index + 1} — auto-detect it and try again",
            )
        rim_spec = rim_part["content"].decode("utf-8", "replace").strip()
        auto_field = f"auto_rim_{index}" if numbered else "auto_rim"
        auto_rim_part = parts.get(auto_field)
        auto_rim = bool(
            auto_rim_part
            and auto_rim_part.get("content", b"").decode("utf-8", "replace").strip()
            == "1"
        )
        # Pages predating the explicit flag sent only `rim`. Preserve their whole-hoop
        # expansion when the box is parseable and in frame.
        frame_dims: tuple[int, int] | None = None
        if auto_rim_part is None:
            try:
                frame_dims = ffmpeg.probe_dimensions(video_path)
                raw_x, raw_y, raw_w, raw_h = parse_rim_spec(rim_spec)
                auto_rim = (
                    raw_x + raw_w <= frame_dims[0]
                    and raw_y + raw_h <= frame_dims[1]
                )
            except (DetectorError, ffmpeg.FFmpegError):
                auto_rim = False
        if auto_rim:
            try:
                dims = frame_dims or ffmpeg.probe_dimensions(video_path)
                rim_box = _normalize_auto_rim_spec(rim_spec, dims)
            except ffmpeg.FFmpegError as exc:
                raise WebError(HTTPStatus.BAD_REQUEST, str(exc)) from exc
            rim_spec = ",".join(str(value) for value in rim_box)
        specs.append(rim_spec)
    return specs


def _rim_spec_groups_for_videos(
    parts: dict[str, dict], video_paths: list[Path]
) -> list[list[str]]:
    """Return one or two reviewed hoop boxes for each source video."""
    primary = _rim_specs_for_videos(parts, video_paths)
    groups = [[spec] for spec in primary]
    numbered = len(video_paths) > 1
    for index, video_path in enumerate(video_paths):
        field = f"rim_alt_{index}" if numbered else "rim_alt"
        alt_part = parts.get(field)
        if not alt_part or not alt_part.get("content", b"").strip():
            continue
        auto_field = f"auto_rim_alt_{index}" if numbered else "auto_rim_alt"
        alt_parts = {
            "rim": alt_part,
            "auto_rim": parts.get(auto_field, {"content": b"0"}),
        }
        groups[index].append(
            _rim_specs_for_videos(alt_parts, [video_path])[0]
        )
    return groups


def _opening_groups(parts: dict[str, dict], rims: list[list[str]]) -> list[list[list[float] | None]]:
    """Optional physical hoop openings, independent of the padded crop bounds."""
    import math
    result = []
    for index, group in enumerate(rims):
        openings = []
        for hoop, rim in enumerate(group):
            name = "opening" + ("_alt" if hoop else "")
            if len(rims) > 1:
                name += f"_{index}"
            raw = parts.get(name, {}).get("content", b"").decode("utf-8", "replace").strip()
            opening = None
            if raw:
                try:
                    opening = [float(x) for x in raw.split(",")]
                    a, b, y = opening
                    x0, y0, w, h = map(int, rim.split(","))
                    if not (all(math.isfinite(v) for v in opening) and x0 <= a < b <= x0+w and y0 <= y < y0+h):
                        raise ValueError()
                except ValueError:
                    raise WebError(HTTPStatus.BAD_REQUEST, f"{name} must be left,right,y inside its hoop box") from None
            openings.append(opening)
        result.append(openings)
    return result


def _auto_tag_player1(state: AppState, video_path: Path, log: list[str], progress_cb=None) -> int:
    """Render appearance suggestions without assigning a shot or assist role."""
    profile = state.player_profile
    if profile is None:
        return 0
    if not (profile / player_identity.PROFILE_FILENAME).is_file():
        log.append(f"Player 1 auto-tag: profile not found at {profile}")
        return 0
    try:
        profile_data = player_identity.load_profile(profile)
    except player_identity.PlayerIdentityError as exc:
        log.append(f"Player 1 auto-tag: skipped ({exc})")
        return 0
    if not profile_data.get("automatic_eligible", False):
        log.append("Player 1: generating review suggestions from the learned profile")
    try:
        payload = _capture(
            log, pipeline.match_primary_player, video_path, state.workdir, profile,
            progress_cb=progress_cb,
        )
    except pipeline.PipelineError as exc:
        log.append(f"Player 1 auto-tag: skipped ({exc})")
        return 0
    confident = {
        int(clip["index"])
        for clip in payload.get("clips", [])
        if clip.get("verdict") == "confident"
    }
    log.append(
        f"Player 1 (#15): suggested {len(confident)} appearance match(es) for review; "
        "visibility is not treated as a shot or assist"
    )
    return len(confident)


def _run_detect_pipeline(
    state: AppState,
    video_path: Path,
    detector_name: str,
    *,
    log: list[str] | None = None,
    progress_cb: Callable[[str, float], None] | None = None,
    detected_events: list | None = None,
    match_players: bool = False,
    **detect_options,
) -> list[str]:
    """Detect and cut an already-saved video with *detector_name*.

    The WORKER-thread body shared by both upload routes: the manual (`/api/upload`) and
    rim (`/api/autolabel`) flows differ only in which detector + options they pass in.
    *video_path* was already streamed to disk + validated on the request thread; the
    optional *progress_cb* is threaded into the slow ops so the bar reflects real work.
    Player-profile matching produces review images only; it never assigns an action.
    """
    state.video = video_path
    log = log if log is not None else []
    events = detected_events
    if events is None:
        events = _capture(
            log, pipeline.detect, video_path, detector_name, state.workdir,
            progress_cb=progress_cb, **detect_options,
        )
    log.append(f"detected {len(events)} candidate event(s)")
    clips = _capture(log, pipeline.cut, video_path, state.workdir, progress_cb=progress_cb)
    log.append(f"cut {len(clips)} clip(s)")
    if match_players:
        _auto_tag_player1(state, video_path, log, progress_cb=progress_cb)
    else:
        log.append("Appearance matching skipped (optional)")
    return events


def _materialize_timestamps(workdir: Path, parts: dict[str, dict]) -> Path | None:
    """Write the timestamps the user supplied to a file the manual detector can read.

    Priority: an explicitly dropped ``timestamps_file`` (CSV/JSON), else pasted
    ``timestamps`` text (written as a CSV, one time per line). Returns ``None`` when
    neither is present or both are empty.

    Side-effect: also writes ``<workdir>/labels.csv`` as the reusable ground-truth
    artifact whenever timestamps are present. For pasted text and dropped CSV the content
    is already CSV so it is written verbatim; for a dropped JSON the times are serialised
    to ``time,note`` lines. The function's return value (the detector's timestamps path)
    is unchanged.
    """
    file_part = parts.get("timestamps_file")
    if file_part and file_part["filename"] and file_part["content"].strip():
        suffix = Path(file_part["filename"]).suffix.lower()
        suffix = suffix if suffix in (".csv", ".json") else ".csv"
        out = workdir / f"timestamps{suffix}"
        out.write_bytes(file_part["content"])
        if suffix == ".json":
            _write_labels_csv_from_json(workdir, file_part["content"])
        else:
            (workdir / "labels.csv").write_bytes(file_part["content"])
        return out

    text_part = parts.get("timestamps")
    if text_part:
        text = text_part["content"].decode("utf-8", "replace").strip()
        if text:
            csv_text = text + "\n"
            out = workdir / "timestamps.csv"
            out.write_text(csv_text)
            (workdir / "labels.csv").write_text(csv_text)
            return out
    return None


def _write_labels_csv_from_json(workdir: Path, content: bytes) -> None:
    """Parse a JSON timestamps payload and write ``labels.csv`` as ``time,note`` lines.

    Accepts three shapes the manual detector understands:
    - A bare list of numbers: ``[8, 21]``
    - A list of ``{"t": ...}`` objects (note optional): ``[{"t": 8}, {"t": 21}]``
    - An events envelope: ``{"events": [{"t": 8, "note": "layup"}, ...]}``

    Source of truth for the accepted shapes is ``ManualDetector._from_json`` in
    ``hoopclips/detectors/manual.py`` — keep these in sync so they don't silently drift.
    """
    try:
        data = json.loads(content.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        return
    events: list[dict] = []
    if isinstance(data, dict) and "events" in data:
        raw = data["events"]
    elif isinstance(data, list):
        raw = data
    else:
        return
    for item in raw:
        if isinstance(item, (int, float)):
            events.append({"t": item, "note": ""})
        elif isinstance(item, dict) and "t" in item:
            events.append({"t": item["t"], "note": item.get("note", "")})
    if events:
        # csv.writer quotes notes containing commas/newlines so they survive as one column.
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        for event in events:
            writer.writerow([event["t"], event["note"]])
        (workdir / "labels.csv").write_text(buffer.getvalue())


def _capture(log: list[str], func, *args, **kwargs):
    """Run a pipeline function, folding its stdout prints into *log*."""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        result = func(*args, **kwargs)
    for line in buffer.getvalue().splitlines():
        if line.strip():
            log.append(line.rstrip())
    return result


# ---------------------------------------------------------------------------
# HTTP handler
# ---------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = f"hoopclips/{__version__}"
    protocol_version = "HTTP/1.1"

    # set by serve() onto the server instance
    @property
    def state(self) -> AppState:
        return self.server.state  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args) -> None:  # quieter console
        return

    # -- GET ----------------------------------------------------------------
    def do_GET(self) -> None:
        path = unquote(urlparse(self.path).path)
        try:
            if path == "/":
                self._send_file(INDEX_HTML, "text/html; charset=utf-8")
            elif path == "/api/state":
                with self.state.lock:
                    self._send_json(self.state.snapshot())
            elif path == "/api/progress":
                self._send_json(self.state.progress_view())
            elif path == "/reel":
                self._send_file_with_ranges(self.state.workdir / "reel.mp4", "video/mp4")
            elif path.startswith("/media/"):
                self._serve_media(path[len("/media/"):])
            else:
                self._send_error_json(HTTPStatus.NOT_FOUND, f"no such path: {path}")
        except WebError as exc:
            self._send_error_json(exc.status, exc.message)
        except BrokenPipeError:
            pass
        except Exception as exc:  # pragma: no cover - defensive
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, repr(exc))

    # -- POST ---------------------------------------------------------------
    def do_POST(self) -> None:
        path = unquote(urlparse(self.path).path)
        try:
            if path == "/api/upload":
                self._handle_upload()
            elif path == "/api/autolabel":
                self._handle_autolabel()
            elif path == "/api/primary-player":
                self._handle_primary_player()
            elif path == "/api/target-presence":
                self._handle_target_presence()
            elif path == "/api/target-highlight":
                self._handle_target_highlight()
            elif path == "/api/confirm":
                self._handle_confirm()
            elif path == "/api/reel-order":
                self._handle_reel_order()
            elif path == "/api/assemble":
                self._handle_assemble()
            elif path == "/api/reset":
                self._handle_reset()
            else:
                self._send_error_json(HTTPStatus.NOT_FOUND, f"no such path: {path}")
        except WebError as exc:
            self._send_error_json(exc.status, exc.message)
        except pipeline.PipelineError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
        except players.PlayersError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
        except annotations.AnnotationError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
        except BrokenPipeError:
            pass
        except Exception as exc:  # pragma: no cover - defensive
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, repr(exc))

    def _handle_upload(self) -> None:
        """Stream + validate the upload on the REQUEST thread, then run detect→cut
        on a background worker. Bad input (non-multipart, oversized, missing video, no
        timestamps) still returns an immediate 4xx; the worker reports the rest via
        GET /api/progress. ``self.rfile`` is fully consumed before this returns.
        """
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type:
            raise WebError(HTTPStatus.BAD_REQUEST, "upload must be multipart/form-data")
        content_length = int(self.headers.get("Content-Length", 0))
        if content_length > MAX_UPLOAD_BYTES:
            raise WebError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "upload too large")

        # Reserve the single job slot first (→ 409 if busy) so we don't clobber a running
        # job's workdir; if any request-thread validation below fails, release it again.
        self.state.start_job("upload")
        try:
            workdir = self.state.workdir
            with self.state.lock:
                # Clean the dir before streaming the new video into it, then refuse up
                # front if there isn't room (clearer than a mid-write disk error).
                _reset_workdir(workdir)
                try:
                    doctor.check_free_space(workdir, content_length, "upload")
                except doctor.DiskSpaceError as exc:
                    raise WebError(HTTPStatus.INSUFFICIENT_STORAGE, str(exc))
                parts = _stream_multipart(self.rfile, content_type, content_length, workdir)
            video_paths = _validate_video_parts(parts)
            timestamps_path = _materialize_timestamps(workdir, parts)
            if timestamps_path is None:
                raise WebError(
                    HTTPStatus.BAD_REQUEST,
                    "no timestamps — paste made-basket times (one per line, seconds or "
                    "mm:ss) or drop a CSV/JSON",
                )
        except BaseException:
            # Validation/streaming failed on the request thread: free the job slot so the
            # client can retry, then propagate (do_POST renders the WebError as a 4xx).
            self.state.finish_job(error="cancelled")
            raise

        manual_tags_part = parts.get("manual_tags")
        manual_tags = bool(
            manual_tags_part
            and manual_tags_part["content"].decode("utf-8", "replace").strip() == "1"
        )
        self._spawn_pipeline_worker(
            video_paths, "manual", timestamps=timestamps_path, manual_tags=manual_tags,
            match_players=parts.get("match_players", {}).get("content", b"").strip() == b"1",
        )
        self._send_json({"started": True})

    def _handle_autolabel(self) -> None:
        """Run the rim detector on the upload, using the browser-supplied ``rim`` box.

        No timestamps and no VLM verify pass — the detector's local connected-ball
        trajectory stage filters candidates before Keep/Deny review. Stream + validate on the
        request thread; the rim-detect→cut work runs on a worker, so the
        box-outside-frame / no-makes errors surface via GET /api/progress, not as a
        synchronous 4xx.
        """
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type:
            raise WebError(
                HTTPStatus.BAD_REQUEST, "auto-label upload must be multipart/form-data"
            )
        content_length = int(self.headers.get("Content-Length", 0))
        if content_length > MAX_UPLOAD_BYTES:
            raise WebError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "upload too large")

        self.state.start_job("autolabel")
        try:
            workdir = self.state.workdir
            with self.state.lock:
                _reset_workdir(workdir)
                try:
                    doctor.check_free_space(workdir, content_length, "upload")
                except doctor.DiskSpaceError as exc:
                    raise WebError(HTTPStatus.INSUFFICIENT_STORAGE, str(exc))
                parts = _stream_multipart(self.rfile, content_type, content_length, workdir)
            video_paths = _validate_video_parts(parts)
            rim_specs = _rim_spec_groups_for_videos(parts, video_paths)
            opening_specs = _opening_groups(parts, rim_specs)
        except BaseException:
            self.state.finish_job(error="cancelled")
            raise

        attempts_part = parts.get("attempts")
        include_attempts = bool(
            attempts_part
            and attempts_part["content"].decode("utf-8", "replace").strip() == "1"
        )
        self._spawn_pipeline_worker(
            video_paths, "rim", rim_specs=rim_specs, opening_specs=opening_specs, verify=False,
            passthrough=not include_attempts,
            match_players=parts.get("match_players", {}).get("content", b"").strip() == b"1",
        )
        self._send_json({"started": True})

    def _handle_primary_player(self) -> None:
        data = self._read_json()
        if not isinstance(data, dict):
            raise WebError(HTTPStatus.BAD_REQUEST, "expected a JSON object")
        if "name" not in data:
            raise WebError(HTTPStatus.BAD_REQUEST, "primary player name is required")
        with self.state.lock:
            annotations.configure_primary_player(
                self.state.workdir, str(data.get("name") or "")
            )
            snapshot = self.state.snapshot()
        self._send_json(snapshot)

    def _handle_target_presence(self) -> None:
        """Persist an explicit identity review without implying who took the shot."""
        data = self._read_json()
        if not isinstance(data, dict):
            raise WebError(HTTPStatus.BAD_REQUEST, "expected a JSON object")
        player = str(data.get("player") or "p01").strip().lower()

        def indices(field: str) -> set[int]:
            raw = data.get(field, [])
            if not isinstance(raw, list):
                raise WebError(HTTPStatus.BAD_REQUEST, f"{field} must be an array")
            parsed: set[int] = set()
            for value in raw:
                try:
                    index = int(value)
                except (TypeError, ValueError):
                    raise WebError(
                        HTTPStatus.BAD_REQUEST, f"bad clip index {value!r}"
                    ) from None
                parsed.add(index)
            return parsed

        present = indices("present")
        absent = indices("absent")
        if not present and not absent:
            raise WebError(
                HTTPStatus.BAD_REQUEST, "present or absent must contain a clip index"
            )
        with self.state.lock:
            valid = {
                _clip_index(path.name)
                for directory in ("review", "confirmed", "unavailable")
                for path in (self.state.workdir / directory).glob("clip_*.mp4")
            }
            unknown = sorted((present | absent) - valid)
            if unknown:
                raise WebError(
                    HTTPStatus.BAD_REQUEST, f"no clip with index {unknown[0]}"
                )
            annotations.update_target_presence(
                self.state.workdir,
                player,
                present_indices=present,
                absent_indices=absent,
                source="human",
            )
            snapshot = self.state.snapshot()
        self._send_json(snapshot)

    def _handle_target_highlight(self) -> None:
        """Persist a reviewed #15 shot/assist/none action role for existing clips."""
        data = self._read_json()
        if not isinstance(data, dict):
            raise WebError(HTTPStatus.BAD_REQUEST, "expected a JSON object")
        player = str(data.get("player") or "p01").strip().lower()

        def indices(field: str) -> set[int]:
            raw = data.get(field, [])
            if not isinstance(raw, list):
                raise WebError(HTTPStatus.BAD_REQUEST, f"{field} must be an array")
            parsed: set[int] = set()
            for value in raw:
                try:
                    parsed.add(int(value))
                except (TypeError, ValueError):
                    raise WebError(
                        HTTPStatus.BAD_REQUEST, f"bad clip index {value!r}"
                    ) from None
            return parsed

        shots = indices("shots")
        assists = indices("assists")
        none = indices("none")
        reviewed = shots | assists | none
        if not reviewed:
            raise WebError(
                HTTPStatus.BAD_REQUEST,
                "shots, assists or none must contain a clip index",
            )
        with self.state.lock:
            valid = {
                _clip_index(path.name)
                for directory in ("review", "confirmed", "unavailable")
                for path in (self.state.workdir / directory).glob("clip_*.mp4")
            }
            unknown = sorted(reviewed - valid)
            if unknown:
                raise WebError(
                    HTTPStatus.BAD_REQUEST, f"no clip with index {unknown[0]}"
                )
            annotations.update_target_highlights(
                self.state.workdir,
                player,
                shot_indices=shots,
                assist_indices=assists,
                none_indices=none,
            )
            snapshot = self.state.snapshot()
        self._send_json(snapshot)

    def _handle_confirm(self) -> None:
        data = self._read_json()
        if not isinstance(data, dict):
            raise WebError(HTTPStatus.BAD_REQUEST, "expected a JSON object")
        keep = str(data.get("keep", "")).strip()
        unavailable = str(data.get("unavailable", "")).strip()
        denied = str(data.get("deny", "")).strip()
        if not keep and not unavailable and not denied:
            raise WebError(HTTPStatus.BAD_REQUEST, "no clips selected to confirm")
        scorer_overrides: dict[int, str] = {}
        raw_overrides = data.get("scorer_overrides", data.get("shooters"))
        if raw_overrides is not None and not isinstance(raw_overrides, dict):
            raise WebError(HTTPStatus.BAD_REQUEST, "scorer_overrides must be an object")
        if isinstance(raw_overrides, dict):
            for raw_index, raw_player in raw_overrides.items():
                try:
                    index = int(raw_index)
                except (TypeError, ValueError):
                    raise WebError(
                        HTTPStatus.BAD_REQUEST, f"bad clip index {raw_index!r}"
                    ) from None
                player = str(raw_player).strip().lower()
                if player not in annotations.SCORER_IDS:
                    raise WebError(
                        HTTPStatus.BAD_REQUEST,
                        f"bad player {raw_player!r} for clip {index} — use p00..p05",
                    )
                scorer_overrides[index] = player
        with self.state.lock:
            log: list[str] = []
            _capture(
                log, pipeline.confirm, self.state.workdir, keep,
                unavailable_spec=unavailable, deny_spec=denied, scorer_overrides=scorer_overrides,
            )
            snapshot = self.state.snapshot()
        snapshot["log"] = log
        self._send_json(snapshot)

    def _handle_reel_order(self) -> None:
        """Persist the drag-sorted confirmed queue and invalidate an old reel."""
        data = self._read_json()
        if not isinstance(data, dict):
            raise WebError(HTTPStatus.BAD_REQUEST, "expected a JSON object")
        raw_indices = data.get("indices")
        if not isinstance(raw_indices, list):
            raise WebError(HTTPStatus.BAD_REQUEST, "indices must be an array")
        indices: list[int] = []
        for value in raw_indices:
            if isinstance(value, bool):
                raise WebError(HTTPStatus.BAD_REQUEST, f"bad clip index {value!r}")
            try:
                indices.append(int(value))
            except (TypeError, ValueError):
                raise WebError(HTTPStatus.BAD_REQUEST, f"bad clip index {value!r}") from None
        with self.state.lock:
            pipeline.save_reel_order(self.state.workdir, indices)
            # An existing reel no longer matches the queue; remove this derived artifact
            # so the page clearly asks the user to assemble the newly ordered version.
            (self.state.workdir / "reel.mp4").unlink(missing_ok=True)
            snapshot = self.state.snapshot()
        snapshot["log"] = ["saved reel order — assemble to create the reordered video"]
        self._send_json(snapshot)

    def _handle_assemble(self) -> None:
        """Assemble the confirmed clips into reel.mp4 on a background worker.

        There is no upload to stream, but a request body (e.g. a JSON ``{}`` or an empty
        multipart envelope) may still arrive — drain it before returning so HTTP/1.1
        keep-alive stays in sync. Progress is threaded from ``pipeline.assemble``.
        """
        content_type = self.headers.get("Content-Type", "")
        if "application/json" in content_type:
            data = self._read_json()
            if not isinstance(data, dict):
                raise WebError(HTTPStatus.BAD_REQUEST, "expected a JSON object")
        else:
            self._drain_request_body()
            data = {}
        raw_player = str(data.get("player") or "all").strip()
        player = None if raw_player.casefold() == "all" else raw_player
        if player is not None and len(player) > 80:
            raise WebError(HTTPStatus.BAD_REQUEST, "player filter is too long")
        self.state.start_job("assemble")
        out = self.state.workdir / "reel.mp4"

        def body() -> tuple[dict, list[str]]:
            log: list[str] = []
            cb = lambda phase, frac: self.state.set_progress(phase, frac)
            _capture(
                log, pipeline.assemble, self.state.workdir, out,
                player=player, progress_cb=cb,
            )
            return self.state.snapshot(), log

        self._spawn_worker(body)
        self._send_json({"started": True})

    # -- background worker --------------------------------------------------
    def _spawn_pipeline_worker(
        self,
        video_paths: list[Path],
        detector_name: str,
        *,
        rim_specs: list[list[str]] | None = None,
        opening_specs: list[list[list[float] | None]] | None = None,
        **detect_options,
    ) -> None:
        """Combine *video_paths*, then run detect→cut on a daemon thread.

        The heavy ffmpeg work runs OUTSIDE any held ``state.lock`` (only ``set_progress``/
        ``finish_job`` take the lock, briefly). On the friendly pipeline errors we reuse
        the existing user-facing messages; everything else is reported verbatim.
        """
        state = self.state
        manual_tags = bool(detect_options.pop("manual_tags", False))
        match_players = bool(detect_options.pop("match_players", False))

        def body() -> tuple[dict, list[str]]:
            log: list[str] = []
            cb = lambda phase, frac: state.set_progress(phase, frac)
            if len(video_paths) > 1:
                state.set_progress("merge", 0.0)
            video_path = _capture(log, source.resolve, video_paths, state.workdir)
            if len(video_paths) > 1:
                state.set_progress("merge", 1.0)
            detected_events = None
            if detector_name == "rim" and rim_specs is not None:
                detected_events = _capture(
                    log,
                    pipeline.detect_video_parts,
                    video_paths,
                    detector_name,
                    state.workdir,
                    options_by_part=[{"rims": specs, **({"openings": opening_specs[i]}
                                    if opening_specs is not None else {})}
                                    for i, specs in enumerate(rim_specs)],
                    output_video=video_path,
                    progress_cb=cb,
                    **detect_options,
                )
            events = _run_detect_pipeline(
                state, video_path, detector_name, log=log, progress_cb=cb,
                detected_events=detected_events, match_players=match_players, **detect_options,
            )
            if detector_name == "manual" and manual_tags:
                count = manual_benchmarks.record_manual_tags(state.workdir, video_paths, events)
                log.append(f"saved {count} manual tag(s) as the local detector benchmark")
            elif detector_name == "rim":
                report = manual_benchmarks.score_auto_labels(state.workdir, video_paths, events)
                if report:
                    precision_text = (
                        f"precision {report['precision']:.3f}, F1 {report['f1']:.3f}"
                        if report['precision'] is not None else "precision unavailable: labels are not exhaustive"
                    )
                    log.append(
                        "manual benchmark: "
                        f"{report['matched_count']}/{report['truth_count']} makes matched "
                        f"(recall {report['recall']:.3f}, {precision_text}; "
                        f"±{report['match_window_s']:.1f}s)"
                    )
            return state.snapshot(), log

        self._spawn_worker(body, autolabel=(detector_name == "rim"))

    def _spawn_worker(self, body: Callable[[], tuple[dict, list[str]]],
                      *, autolabel: bool = False) -> None:
        """Run *body* on a daemon thread, funnelling its result/errors into the job record.

        *body* returns ``(snapshot, log)`` on success; the snapshot is finished with its
        ``log`` attached so the client renders the result from the same /api/progress
        payload. Expected pipeline/detector errors become a friendly ``finish_job(error=)``;
        an unexpected exception is reported as ``repr(exc)``.
        """
        state = self.state

        def run() -> None:
            try:
                snapshot, log = body()
                snapshot["log"] = log
                state.finish_job(snapshot=snapshot)
            except pipeline.PipelineError as exc:
                # The rim flow's PipelineError is almost always "no candidate events" —
                # surface the same hoop-box hint the synchronous route used to send.
                msg = (
                    "no makes found — adjust the rim box over the hoop and try again"
                    if autolabel else str(exc)
                )
                state.finish_job(error=msg)
            except DetectorError as exc:
                state.finish_job(error=str(exc))
            except players.PlayersError as exc:
                state.finish_job(error=str(exc))
            except source.SourceError as exc:
                state.finish_job(error=str(exc))
            except Exception as exc:  # pragma: no cover - defensive
                state.finish_job(error=repr(exc))

        threading.Thread(target=run, daemon=True).start()

    def _drain_request_body(self) -> None:
        """Read and discard any request body so HTTP/1.1 keep-alive stays in sync."""
        length = int(self.headers.get("Content-Length", 0))
        if length > MAX_UPLOAD_BYTES:
            raise WebError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "upload too large")
        remaining = length
        while remaining > 0:
            chunk = self.rfile.read(min(65536, remaining))
            if not chunk:
                break
            remaining -= len(chunk)

    def _handle_reset(self) -> None:
        """Clear pipeline state. scope='results' keeps the uploaded video (re-label
        without re-dragging); scope='full' also removes it (back to the drop-zone).
        Never touches the central training dataset/ — that lives outside the workdir."""
        data = self._read_json()
        scope = str(data.get("scope", "results")).strip()
        if scope not in ("results", "full"):
            raise WebError(HTTPStatus.BAD_REQUEST, f"unknown reset scope: {scope!r}")
        with self.state.lock:
            _reset_workdir(self.state.workdir)
            removed_video = False
            if scope == "full" and self.state.video is not None:
                with contextlib.suppress(FileNotFoundError):
                    self.state.video.unlink()
                self.state.video = None
                removed_video = True
            snapshot = self.state.snapshot()
        snapshot["log"] = [
            "cleared clips, labels and reel"
            + (" — removed the loaded video" if removed_video else " — kept the loaded video")
        ]
        self._send_json(snapshot)

    # -- media serving ------------------------------------------------------
    def _serve_media(self, rel: str) -> None:
        target = _resolve_within(self.state.workdir, rel)
        if target.suffix.lower() == ".png":
            self._send_file(target, "image/png")
        else:
            self._send_file_with_ranges(target, "video/mp4")

    # -- request helpers ----------------------------------------------------
    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", 0))
        if length > MAX_UPLOAD_BYTES:
            raise WebError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "upload too large")
        return self.rfile.read(length) if length else b""

    def _read_json(self) -> dict:
        body = self._read_body()
        if not body:
            return {}
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise WebError(HTTPStatus.BAD_REQUEST, f"bad JSON body: {exc}") from exc

    # -- response helpers ---------------------------------------------------
    def _send_json(self, payload: dict, status: int = HTTPStatus.OK) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_error_json(self, status: int, message: str) -> None:
        with contextlib.suppress(Exception):
            self._send_json({"error": message}, status=status)

    def _send_file(self, path: Path, content_type: str) -> None:
        if not path.exists() or not path.is_file():
            raise WebError(HTTPStatus.NOT_FOUND, f"not found: {path.name}")
        data = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_file_with_ranges(self, path: Path, content_type: str) -> None:
        """Serve a (video) file honoring a single Range request so the browser can seek."""
        if not path.exists() or not path.is_file():
            raise WebError(HTTPStatus.NOT_FOUND, f"not found: {path.name}")
        size = path.stat().st_size
        range_header = self.headers.get("Range")
        start, end = 0, size - 1
        partial = False
        if range_header:
            match = re.match(r"bytes=(\d*)-(\d*)", range_header.strip())
            if match:
                raw_start, raw_end = match.group(1), match.group(2)
                if raw_start:
                    start = int(raw_start)
                    end = int(raw_end) if raw_end else size - 1
                elif raw_end:  # suffix range: last N bytes
                    start = max(0, size - int(raw_end))
                start = min(start, size - 1)
                end = min(end, size - 1)
                if start > end:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                partial = True
        length = end - start + 1
        self.send_response(HTTPStatus.PARTIAL_CONTENT if partial else HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with path.open("rb") as handle:
            handle.seek(start)
            remaining = length
            while remaining > 0:
                chunk = handle.read(min(64 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)


def _resolve_within(root: Path, rel: str) -> Path:
    """Resolve *rel* under *root*, rejecting anything that escapes the workdir."""
    root = root.resolve()
    target = (root / rel).resolve()
    if root != target and root not in target.parents:
        raise WebError(HTTPStatus.FORBIDDEN, "path outside the workdir")
    return target


def _reset_workdir(workdir: Path) -> None:
    """Clear prior pipeline state so a new upload starts clean (single-session model)."""
    workdir.mkdir(parents=True, exist_ok=True)
    for name in ("review", "confirmed", "unavailable", "players", "player_matches"):
        shutil.rmtree(workdir / name, ignore_errors=True)
    for name in ("candidates.json", "clips.json", "players.json", "ranking.json",
                 annotations.STATE_FILENAME, annotations.LEGACY_FILENAME,
                 "review.html", "reel.mp4", "reel.concat.txt",
                 pipeline.REEL_ORDER_FILENAME,
                 manual_benchmarks.REPORT_FILENAME,
                 "labels.csv", "timestamps.csv", "timestamps.json",
                 "source_parts.json"):
        with contextlib.suppress(FileNotFoundError):
            (workdir / name).unlink()
    # Backstop: sweep any leftover streamed-upload temp file from an aborted request.
    for temp_path in workdir.glob("*.part"):
        temp_path.unlink(missing_ok=True)


def make_server(
    workdir: Path,
    host: str,
    port: int,
    *,
    player_profile: Path | None = None,
) -> ThreadingHTTPServer:
    """Build (but do not start) the server bound to *host*:*port* for *workdir*."""
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    merged = workdir / source.MERGED_NAME
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.state = AppState(  # type: ignore[attr-defined]
        workdir=workdir,
        video=merged if merged.is_file() else None,
        player_profile=Path(player_profile) if player_profile is not None else None,
    )
    httpd.daemon_threads = True
    return httpd


def serve(
    workdir: Path,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
) -> None:
    """Run the web UI until interrupted. Localhost only by default."""
    configured_profile = os.environ.get("HOOPCLIPS_PLAYER1_PROFILE", "").strip()
    player_profile = (
        Path(configured_profile).expanduser()
        if configured_profile
        else HERE.parents[2] / "player-profiles" / "player-1"
    )
    if not (player_profile / player_identity.PROFILE_FILENAME).is_file():
        player_profile = None
    httpd = make_server(
        workdir, host, port, player_profile=player_profile
    )
    bound_host, bound_port = httpd.server_address[0], httpd.server_address[1]
    url = f"http://{bound_host}:{bound_port}/"
    print(f"hoopclips v{__version__} web UI on {url}  (workdir: {Path(workdir).resolve()})")
    if player_profile is not None:
        print(f"Player 1 (#15) auto-tag profile: {player_profile.resolve()}")
    print("drop a game video + paste made-basket times, then confirm clips and assemble.")
    print("Ctrl-C to stop.")
    if open_browser and not os.environ.get("HOOPCLIPS_NO_BROWSER"):
        with contextlib.suppress(Exception):
            webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopping…")
    finally:
        httpd.shutdown()
        httpd.server_close()
