"""Stdlib http.server backend for the hoopclips web UI.

Single user, localhost only. No third-party runtime dependency: it parses the one
multipart upload by hand (the stdlib ``cgi`` helper is gone in 3.13+), drives the
existing :mod:`hoopclips.pipeline` functions, and serves the workdir's clip MP4s and
roster PNGs with HTTP range support so the browser ``<video>`` element can seek.

Routes
------
GET  /                 the single page (``index.html`` next to this module)
GET  /api/state        JSON snapshot of the workdir pipeline state
POST /api/upload       multipart: ``video`` file (+ optional ``timestamps`` text or
                       ``timestamps_file``) → detect + cut + players + associate, returns
                       state
POST /api/autolabel    multipart: ``video`` file + ``rim`` ``x,y,w,h`` box → rim detector
                       (no verify pass) detect + cut + players + associate, returns state
POST /api/confirm      JSON ``{"keep": "1,3-5", "uncounted": "2", "shooters": {"3": "5"}}``
                       → pipeline.confirm; ``keep`` → confirmed/, ``uncounted`` → uncounted/
                       (pre-game/warmup makes), ``shooters`` {clip_index: jersey} → the
                       manifest ``player`` field (who-shot ground truth); returns state
POST /api/assemble     → pipeline.assemble → ``reel.mp4``, returns ``{"reel": ...}``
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
import os
import re
import shutil
import threading
import webbrowser
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from hoopclips import doctor, pipeline, players
from hoopclips.detectors import DetectorError
from hoopclips.events import load_events

HERE = Path(__file__).resolve().parent
INDEX_HTML = HERE / "index.html"

# An absurd-value guard, not a memory limit: uploads stream to disk in bounded chunks, so
# RAM is no longer the constraint — the real ceiling is free disk (see the disk preflight
# in the upload handlers). This only rejects a wildly oversized Content-Length up front.
MAX_UPLOAD_BYTES = 64 * 1024 * 1024 * 1024  # 64 GiB
_VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}

# The ordered phase sequence each job walks through, used to drive the per-job step
# counter the UI shows ("Cutting clips… (2/3)"). The worker for each route emits these
# phase labels in this order via ``progress_cb`` → ``set_progress``; the counter is
# derived from the active phase's position, so adding a phase here (and emitting it from
# the pipeline) is all it takes to update the "(N/M)" — no hardcoded "/3" anywhere.
# Keep these in step with the phase labels the matching pipeline ops report:
#   manual detect → "detect", rim scan → "scan", cut → "cut",
#   players_scan → "players", assemble → "assemble".
_JOB_PHASES = {
    "upload": ("detect", "cut", "players"),     # manual detector: detect → cut → players
    "autolabel": ("scan", "cut", "players"),    # rim detector: scan → cut → players
    "assemble": ("assemble",),                  # single step
}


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
    # The ordered phase sequence the running job will walk through (e.g.
    # ["detect", "cut", "players"]). The worker declares it at ``start_job`` time; the
    # current step number is derived from the active phase's position in this list, so
    # the "(N/M)" counter the client renders is DYNAMIC — adding a phase to a job's
    # sequence (e.g. a future "transcode" step) updates both N and M with no further
    # change here or in the client.
    phases: tuple[str, ...] = ()

    def start_job(self, name: str, phases: "Sequence[str] | None" = None) -> None:
        """Begin a job named *name* walking *phases* in order, or raise 409 if one is
        already running.

        Resets the progress record. *phases* is the ordered phase sequence this job will
        emit (used to derive the per-job step counter); pass ``None`` for a job with no
        meaningful multi-step sequence. A job is "running" while ``job`` is set and not yet
        ``done``; a finished job (done=True) does not block the next one.
        """
        with self.lock:
            if self.job is not None and not self.done:
                raise WebError(HTTPStatus.CONFLICT, "a job is already running")
            self.job = name
            self.phases = tuple(phases or ())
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

    def _step_view(self) -> tuple[int | None, int | None]:
        """Derive (step, steps) from the current phase's position in ``phases``.

        Must be called with ``lock`` held. ``steps`` is the length of the declared phase
        sequence; ``step`` is the 1-based index of the active ``phase`` within it. Returns
        ``(None, None)`` when the job declared no sequence or the active phase isn't part
        of it (so the client simply omits the counter)."""
        steps = len(self.phases)
        if steps == 0 or self.phase not in self.phases:
            return None, steps or None
        return self.phases.index(self.phase) + 1, steps

    def finish_job(self, error: str | None = None, snapshot: dict | None = None) -> None:
        """Mark the running job complete, carrying either an error or a result snapshot."""
        with self.lock:
            self.done = True
            self.error = error
            self.result_snapshot = snapshot

    def progress_view(self) -> dict:
        """A JSON-safe view of the progress record for GET /api/progress.

        ``step``/``steps`` describe progress through the job's phase sequence (e.g. 2/3
        while cutting in a detect→cut→players job); both are ``null`` for a single-step or
        sequence-less job, and the client omits the "(N/M)" counter then."""
        with self.lock:
            step, steps = self._step_view()
            return {
                "running": self.job is not None and not self.done,
                "job": self.job,
                "phase": self.phase,
                "percent": self.percent,
                "step": step,
                "steps": steps,
                "done": self.done,
                "error": self.error,
                "snapshot": self.result_snapshot,
            }

    def snapshot(self) -> dict:
        """A JSON-safe view of the current (root) pipeline state, read off the workdir."""
        return build_snapshot(
            self.workdir, video_name=self.video.name if self.video else None
        )


def _clip_index(name: str) -> int:
    return int(name.split("_")[1])


def _clip_entry(
    path: Path,
    where: str,
    ranking: dict[int, dict],
    association: dict[int, dict] | None = None,
    media_base: str = "/media",
) -> dict:
    index = _clip_index(path.name)
    entry = {
        "index": index,
        "name": path.name,
        "src": f"{media_base}/{where}/{path.name}",
    }
    rank = ranking.get(index)
    if rank:
        entry["verdict"] = rank["verdict"]
        entry["score"] = rank["score"]
    # Per-clip presence hint: which roster ids are associated, plus the exact attributed
    # player (when the input carried one). The client matches roster id/color on these.
    assoc = (association or {}).get(index)
    if assoc:
        entry["players"] = list(assoc.get("players") or [])
        entry["color_shares"] = assoc.get("color_shares") or {}
        if assoc.get("attributed_player"):
            entry["attributed_player"] = assoc["attributed_player"]
    return entry


def build_snapshot(
    workdir: Path,
    *,
    video_name: str | None = None,
    media_base: str = "/media",
) -> dict:
    """A JSON-safe view of one workdir's pipeline state (clips, roster, reel).

    ``media_base`` prefixes each clip's ``src`` — ``/media`` for the legacy root workdir,
    ``/media/sessions/<id>`` for a per-video session so the browser fetches the right file.
    ``video_name`` is the source filename; when omitted it is read from ``source.txt`` (the
    multi-session uploads write it there). This is the single source of snapshot shape for
    both the root session and per-video sessions."""
    wd = Path(workdir)
    if video_name is None:
        with contextlib.suppress(OSError):
            video_name = (wd / "source.txt").read_text().strip() or None

    # All three JSON reads are guarded: /api/state and /api/sessions may poll a session dir
    # WHILE its worker is mid-write, so a partial/!malformed file must degrade to empty, not
    # 500 (which would also leak repr(exc) to the client).
    roster = None
    roster_path = wd / "players.json"
    if roster_path.exists():
        with contextlib.suppress(json.JSONDecodeError, KeyError, OSError):
            roster = json.loads(roster_path.read_text())

    ranking: dict[int, dict] = {}
    ranking_path = wd / "ranking.json"
    if ranking_path.exists():
        with contextlib.suppress(json.JSONDecodeError, KeyError, OSError):
            ranking = {e["index"]: e for e in json.loads(ranking_path.read_text())["events"]}

    # clip→player association (IDEA-019). A PRESENCE HINT (per-roster-color motion share,
    # same-colored players merge), not verified attribution — the client uses it only to
    # filter/narrow review, never as ground-truth "who scored".
    association: dict[int, dict] = {}
    assoc_path = wd / "clip_players.json"
    if assoc_path.exists():
        with contextlib.suppress(json.JSONDecodeError, KeyError, OSError):
            association = {
                c["index"]: c for c in json.loads(assoc_path.read_text())["clips"]
            }

    clips = [
        _clip_entry(p, "review", ranking, association, media_base)
        for p in sorted((wd / "review").glob("clip_*.mp4"))
    ]
    confirmed = [
        _clip_entry(p, "confirmed", ranking, association, media_base)
        for p in sorted((wd / "confirmed").glob("clip_*.mp4"))
    ]
    # The third bucket: pre-game/warmup makes set aside via the "Not counted" action — out
    # of the reel, captured as make+counted:false (never non_make). Surface it so a reload
    # reflects the third state.
    uncounted = [
        _clip_entry(p, "uncounted", ranking, None, media_base)
        for p in sorted((wd / "uncounted").glob("clip_*.mp4"))
    ]
    reel = wd / "reel.mp4"
    return {
        "workdir": str(wd),
        "video": video_name,
        "roster": roster,
        "clips": clips,
        "confirmed": confirmed,
        "uncounted": uncounted,
        "reel": "/reel" if reel.exists() else None,
    }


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
    in RAM. The ``file_field`` part (the one with a filename) is streamed in bounded
    chunks to a ``.part`` temp file in *dest_dir* and renamed into place on completion;
    every other (text) field is accumulated in memory, capped at ``max_field_bytes``.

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
            if name is not None and filename is not None and name == file_field:
                part = _stream_file_part(scanner, dest_dir, filename, tail_keep)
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
        final_path = dest_dir / _safe_name(part["filename"])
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
    scanner: "_MultipartScanner", dest_dir: Path, filename: str, tail_keep: int
) -> dict:
    """Stream one part's body to a ``dest_dir/<safe>.part`` temp file.

    Returns ``{"filename": str, "path": Path}`` where ``path`` is the ``.part`` temp file;
    :func:`_stream_multipart` renames it to its final name only after the whole body has
    parsed cleanly. A mid-stream write failure unlinks the temp file before re-raising, so
    no orphaned ``.part`` survives.
    """
    safe = _safe_name(filename)
    temp_path = dest_dir / (safe + ".part")
    try:
        with temp_path.open("wb") as handle:
            for piece in scanner.iter_part_body(tail_keep):
                handle.write(piece)
    except BaseException:
        with contextlib.suppress(OSError):
            temp_path.unlink(missing_ok=True)
        raise
    return {"filename": filename, "path": temp_path}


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


def _run_detect_pipeline(
    state: AppState,
    video_path: Path,
    detector_name: str,
    *,
    workdir: Path | None = None,
    log: list[str] | None = None,
    progress_cb: Callable[[str, float], None] | None = None,
    **detect_options,
) -> list[str]:
    """detect → cut → players → associate for an already-saved video with *detector_name*.

    The WORKER-thread body shared by both upload routes: the manual (`/api/upload`) and
    rim (`/api/autolabel`) flows differ only in which detector + options they pass in.
    *video_path* was already streamed to disk + validated on the request thread; the
    optional *progress_cb* is threaded into the slow ops so the bar reflects real work.
    ``players`` and ``associate`` failures (e.g. no motion on a synthetic clip) are
    non-fatal — the roster + clip→player map are optional review hints, not a gate on
    confirming clips. ``associate`` runs only when ``players`` built a roster.

    Clip padding is chosen here, by cut source: the rim (auto-label) flow gets the tight
    3 s pre / 2 s post (rim events lead the make); the manual upload flow keeps 4 s / 1 s.
    The split lives in :func:`pipeline.padding_for_source` and is passed to ``cut`` as args
    — there is no per-detector dict inside ``cut`` (IDEA-017).
    """
    wd = Path(workdir) if workdir is not None else state.workdir
    state.video = video_path
    log = log if log is not None else []
    events = _capture(
        log, pipeline.detect, video_path, detector_name, wd,
        progress_cb=progress_cb, **detect_options,
    )
    log.append(f"detected {len(events)} candidate event(s)")
    pre, post = pipeline.padding_for_source(detector_name)
    clips = _capture(log, pipeline.cut, video_path, wd,
                     pre=pre, post=post, progress_cb=progress_cb)
    log.append(f"cut {len(clips)} clip(s)")
    roster_built = False
    try:
        _capture(log, pipeline.players_scan, video_path, wd,
                 progress_cb=progress_cb)
        roster_built = True
    except pipeline.PipelineError as exc:
        log.append(f"players: skipped ({exc})")
    # associate needs the roster (players_scan) AND candidates (detect). It is a presence
    # HINT used only to narrow review/Play-all — same as players, a failure is non-fatal.
    if roster_built:
        if progress_cb is not None:
            progress_cb("associate", 0.0)
        try:
            _capture(log, pipeline.associate, video_path, wd)
        except pipeline.PipelineError as exc:
            log.append(f"associate: skipped ({exc})")
        if progress_cb is not None:
            progress_cb("associate", 1.0)
    return log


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
    server_version = "hoopclips-webui"
    protocol_version = "HTTP/1.1"

    # set by serve() onto the server instance
    @property
    def state(self) -> AppState:
        return self.server.state  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args) -> None:  # quieter console
        return

    def _query_session(self) -> str | None:
        """The ``?session=<id>`` query param, or None for the legacy root session."""
        vals = parse_qs(urlparse(self.path).query).get("session")
        return vals[0] if vals else None

    # -- GET ----------------------------------------------------------------
    def do_GET(self) -> None:
        path = unquote(urlparse(self.path).path)
        try:
            if path == "/":
                self._send_file(INDEX_HTML, "text/html; charset=utf-8")
            elif path == "/api/state":
                session = _safe_session(self._query_session())
                if session:
                    wd = _session_dir(self.state.workdir, session)
                    snap = build_snapshot(wd, media_base=f"/media/sessions/{session}")
                    snap["session_id"] = session
                    self._send_json(snap)
                else:
                    with self.state.lock:
                        self._send_json(self.state.snapshot())
            elif path == "/api/sessions":
                self._send_json(self._sessions_view())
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
            elif path == "/api/confirm":
                self._handle_confirm()
            elif path == "/api/assemble":
                self._handle_assemble()
            elif path == "/api/assemble_combined":
                self._handle_assemble_combined()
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
        except BrokenPipeError:
            pass
        except Exception as exc:  # pragma: no cover - defensive
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, repr(exc))

    def _handle_upload(self) -> None:
        """Stream + validate the upload on the REQUEST thread, then run detect→cut→players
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
        session = _safe_session(self._query_session())  # None = legacy root session
        self.state.start_job("upload", _JOB_PHASES["upload"])
        try:
            workdir = _session_dir(self.state.workdir, session)
            with self.state.lock:
                # Clean the (session) dir before streaming the new video into it, then
                # refuse up front if there isn't room (clearer than a mid-write disk error).
                _reset_workdir(workdir)
                try:
                    doctor.check_free_space(workdir, content_length, "upload")
                except doctor.DiskSpaceError as exc:
                    raise WebError(HTTPStatus.INSUFFICIENT_STORAGE, str(exc))
                parts = _stream_multipart(self.rfile, content_type, content_length, workdir)
            video_path = _validate_video_part(parts.get("video"))
            timestamps_path = _materialize_timestamps(workdir, parts)
            if timestamps_path is None:
                raise WebError(
                    HTTPStatus.BAD_REQUEST,
                    "no timestamps — paste made-basket times (one per line, seconds or "
                    "mm:ss) or drop a CSV/JSON",
                )
            if session:
                (workdir / "source.txt").write_text(video_path.name)
        except BaseException:
            # Validation/streaming failed on the request thread: free the job slot so the
            # client can retry, then propagate (do_POST renders the WebError as a 4xx).
            self.state.finish_job(error="cancelled")
            raise

        self._spawn_pipeline_worker(
            video_path, "manual", workdir=workdir, session_id=session,
            timestamps=timestamps_path,
        )
        self._send_json({"started": True, "session_id": session})

    def _handle_autolabel(self) -> None:
        """Run the rim detector on the upload, using the browser-supplied ``rim`` box.

        No timestamps and no verify pass — the rim detector over-triggers by design
        (recall 1.0) and the Keep/Deny step is the filter. Stream + validate on the
        request thread; the rim-detect→cut→players work runs on a worker, so the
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

        session = _safe_session(self._query_session())  # None = legacy root session
        self.state.start_job("autolabel", _JOB_PHASES["autolabel"])
        try:
            workdir = _session_dir(self.state.workdir, session)
            with self.state.lock:
                _reset_workdir(workdir)
                try:
                    doctor.check_free_space(workdir, content_length, "upload")
                except doctor.DiskSpaceError as exc:
                    raise WebError(HTTPStatus.INSUFFICIENT_STORAGE, str(exc))
                parts = _stream_multipart(self.rfile, content_type, content_length, workdir)
            rim_part = parts.get("rim")
            if not rim_part or not rim_part["content"].strip():
                raise WebError(HTTPStatus.BAD_REQUEST, "no rim box — supply rim=x,y,w,h")
            rim_spec = rim_part["content"].decode("utf-8", "replace").strip()
            video_path = _validate_video_part(parts.get("video"))
            if session:
                (workdir / "source.txt").write_text(video_path.name)
        except BaseException:
            self.state.finish_job(error="cancelled")
            raise

        self._spawn_pipeline_worker(
            video_path, "rim", workdir=workdir, session_id=session,
            rim=rim_spec, verify=False,
        )
        self._send_json({"started": True, "session_id": session})

    def _handle_confirm(self) -> None:
        data = self._read_json()
        keep = str(data.get("keep", "")).strip()
        uncounted = str(data.get("uncounted", "")).strip()
        if not keep and not uncounted:
            raise WebError(HTTPStatus.BAD_REQUEST, "no clips selected to confirm")
        # Optional per-clip shooter labels {clip_index: jersey/player}, set in Play-all
        # review mode. They become the manifest `player` field (ground-truth attribution
        # for who shot the ball). Non-integer keys / blank values are ignored defensively.
        shooters: dict[int, str] = {}
        raw = data.get("shooters")
        if isinstance(raw, dict):
            for k, v in raw.items():
                label = str(v).strip()
                if not label:
                    continue
                try:
                    shooters[int(k)] = label
                except (TypeError, ValueError):
                    continue
        session = _safe_session(self._query_session())  # None = legacy root session
        workdir = _session_dir(self.state.workdir, session)
        with self.state.lock:
            log: list[str] = []
            _capture(log, pipeline.confirm, workdir, keep,
                     uncounted_spec=uncounted, shooters=shooters or None)
            if session:
                snapshot = build_snapshot(workdir, media_base=f"/media/sessions/{session}")
                snapshot["session_id"] = session
            else:
                snapshot = self.state.snapshot()
        snapshot["log"] = log
        self._send_json(snapshot)

    def _handle_assemble(self) -> None:
        """Assemble the confirmed clips into reel.mp4 on a background worker.

        There is no upload to stream, but a request body (e.g. a JSON ``{}`` or an empty
        multipart envelope) may still arrive — drain it before returning so HTTP/1.1
        keep-alive stays in sync. Progress is threaded from ``pipeline.assemble``.
        """
        self._drain_request_body()
        self.state.start_job("assemble", _JOB_PHASES["assemble"])
        out = self.state.workdir / "reel.mp4"

        def body() -> tuple[dict, list[str]]:
            log: list[str] = []
            cb = lambda phase, frac: self.state.set_progress(phase, frac)
            _capture(log, pipeline.assemble, self.state.workdir, out, progress_cb=cb)
            return self.state.snapshot(), log

        self._spawn_worker(body)
        self._send_json({"started": True})

    def _sessions_view(self) -> dict:
        """Combined view across every per-video session, in creation order, plus the
        combined reel url. Each session's clips carry a ``/media/sessions/<id>`` src and a
        ``session_id`` so the client can merge them into one review list and resolve each
        clip's own roster."""
        root = self.state.workdir
        sessions = []
        for d in _list_session_dirs(root):
            sid = d.name
            snap = build_snapshot(d, media_base=f"/media/sessions/{sid}")
            snap["session_id"] = sid
            sessions.append(snap)
        reel = root / "reel.mp4"
        return {"sessions": sessions, "reel": "/reel" if reel.exists() else None}

    def _handle_assemble_combined(self) -> None:
        """Assemble ONE reel.mp4 from confirmed clips across every session (session-add
        order, then clip index), on a background worker. Falls back to the legacy root
        workdir when no per-video sessions exist."""
        self._drain_request_body()
        self.state.start_job("assemble", _JOB_PHASES["assemble"])
        root = self.state.workdir
        out = root / "reel.mp4"
        workdirs = _list_session_dirs(root) or [root]

        def body() -> tuple[dict, list[str]]:
            log: list[str] = []
            cb = lambda phase, frac: self.state.set_progress(phase, frac)
            _capture(log, pipeline.assemble_many, workdirs, out, progress_cb=cb)
            return {"reel": "/reel"}, log

        self._spawn_worker(body)
        self._send_json({"started": True})

    # -- background worker --------------------------------------------------
    def _spawn_pipeline_worker(
        self, video_path: Path, detector_name: str,
        *, workdir: Path | None = None, session_id: str | None = None,
        **detect_options,
    ) -> None:
        """Run detect→cut→players for *video_path* on a daemon thread, into *workdir*
        (the legacy root when None, else a per-video session dir). The worker's result
        snapshot uses the matching ``media_base`` so the client fetches the right files.

        The heavy ffmpeg work runs OUTSIDE any held ``state.lock`` (only ``set_progress``/
        ``finish_job`` take the lock, briefly). On the friendly pipeline errors we reuse
        the existing user-facing messages; everything else is reported verbatim.
        """
        state = self.state
        wd = Path(workdir) if workdir is not None else state.workdir
        media_base = f"/media/sessions/{session_id}" if session_id else "/media"

        def body() -> tuple[dict, list[str]]:
            log: list[str] = []
            cb = lambda phase, frac: state.set_progress(phase, frac)
            _run_detect_pipeline(
                state, video_path, detector_name, workdir=wd, log=log, progress_cb=cb,
                **detect_options,
            )
            snap = build_snapshot(wd, video_name=video_path.name, media_base=media_base)
            if session_id:
                snap["session_id"] = session_id
            return snap, log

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
            # Clear every per-video session too — reset starts a fresh batch.
            shutil.rmtree(self.state.workdir / "sessions", ignore_errors=True)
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


def _safe_session(session: str | None) -> str | None:
    """Validate a session id used as a URL/path segment. Returns the id, or ``None`` for the
    legacy root session. Rejects anything that could escape the ``sessions/`` directory."""
    if session is None:
        return None
    s = session.strip()
    if not s:
        return None
    if not re.fullmatch(r"[A-Za-z0-9_-]+", s):
        raise WebError(HTTPStatus.BAD_REQUEST, f"bad session id: {session!r}")
    return s


def _session_dir(root: Path, session: str | None) -> Path:
    """Resolve a session's workdir: the root for the legacy single session, else
    ``root/sessions/<id>`` for a per-video session."""
    sid = _safe_session(session)
    return root if sid is None else root / "sessions" / sid


def _session_sort_key(path: Path) -> tuple[int, str]:
    """Natural order for session dir names like s1, s2, s10 (trailing digits compared as int)."""
    m = re.search(r"(\d+)$", path.name)
    return (int(m.group(1)) if m else 0, path.name)


def _list_session_dirs(root: Path) -> list[Path]:
    """All per-video session workdirs under ``root/sessions``, in creation (id) order."""
    sess_root = root / "sessions"
    if not sess_root.exists():
        return []
    return sorted((d for d in sess_root.glob("*") if d.is_dir()), key=_session_sort_key)


def _reset_workdir(workdir: Path) -> None:
    """Clear prior pipeline state so a new upload starts clean (single-session model)."""
    workdir.mkdir(parents=True, exist_ok=True)
    for name in ("review", "confirmed", "uncounted", "players"):
        shutil.rmtree(workdir / name, ignore_errors=True)
    for name in ("candidates.json", "clips.json", "players.json", "ranking.json",
                 "clip_players.json", "review.html", "reel.mp4", "reel.concat.txt",
                 "labels.csv", "timestamps.csv", "timestamps.json"):
        with contextlib.suppress(FileNotFoundError):
            (workdir / name).unlink()
    # Backstop: sweep any leftover streamed-upload temp file from an aborted request.
    for temp_path in workdir.glob("*.part"):
        temp_path.unlink(missing_ok=True)


def make_server(workdir: Path, host: str, port: int) -> ThreadingHTTPServer:
    """Build (but do not start) the server bound to *host*:*port* for *workdir*."""
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.state = AppState(workdir=workdir)  # type: ignore[attr-defined]
    httpd.daemon_threads = True
    return httpd


def serve(
    workdir: Path,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
) -> None:
    """Run the web UI until interrupted. Localhost only by default."""
    httpd = make_server(workdir, host, port)
    bound_host, bound_port = httpd.server_address[0], httpd.server_address[1]
    url = f"http://{bound_host}:{bound_port}/"
    print(f"hoopclips web UI on {url}  (workdir: {Path(workdir).resolve()})")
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
