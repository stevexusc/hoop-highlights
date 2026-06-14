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
                       ``timestamps_file``) → detect + cut + players, returns state
POST /api/autolabel    multipart: ``video`` file + ``rim`` ``x,y,w,h`` box → rim detector
                       (no verify pass) detect + cut + players, returns state
POST /api/confirm      JSON ``{"keep": "1,3-5"}`` → pipeline.confirm, returns state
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
from dataclasses import dataclass, field
from email.parser import BytesParser
from email.policy import HTTP
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from hoopclips import pipeline, players
from hoopclips.detectors import DetectorError
from hoopclips.events import load_events

HERE = Path(__file__).resolve().parent
INDEX_HTML = HERE / "index.html"

# Generous cap so a hand-paste or small drop can't OOM the box; real games are large but
# this is a localhost single-user tool and the upload streams to disk in chunks anyway.
MAX_UPLOAD_BYTES = 8 * 1024 * 1024 * 1024  # 8 GiB
_VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}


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

    def snapshot(self) -> dict:
        """A JSON-safe view of the current pipeline state, read off the workdir."""
        wd = self.workdir
        roster = None
        roster_path = wd / "players.json"
        if roster_path.exists():
            roster = json.loads(roster_path.read_text())

        ranking: dict[int, dict] = {}
        ranking_path = wd / "ranking.json"
        if ranking_path.exists():
            ranking = {e["index"]: e for e in json.loads(ranking_path.read_text())["events"]}

        clips = [
            _clip_entry(p, "review", ranking)
            for p in sorted((wd / "review").glob("clip_*.mp4"))
        ]
        confirmed = [
            _clip_entry(p, "confirmed", ranking)
            for p in sorted((wd / "confirmed").glob("clip_*.mp4"))
        ]
        reel = wd / "reel.mp4"
        return {
            "workdir": str(wd),
            "video": self.video.name if self.video else None,
            "roster": roster,
            "clips": clips,
            "confirmed": confirmed,
            "reel": "/reel" if reel.exists() else None,
        }


def _clip_index(name: str) -> int:
    return int(name.split("_")[1])


def _clip_entry(path: Path, where: str, ranking: dict[int, dict]) -> dict:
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
    return entry


# ---------------------------------------------------------------------------
# Multipart parsing (minimal, stdlib-only)
# ---------------------------------------------------------------------------

def _parse_multipart(body: bytes, content_type: str) -> dict[str, dict]:
    """Parse a ``multipart/form-data`` body into ``{field_name: part}``.

    Each ``part`` is ``{"filename": str|None, "content": bytes}``. Uses the stdlib email
    parser (the modern replacement for the removed ``cgi.FieldStorage``). Last part wins
    on duplicate field names, which is fine for this form.
    """
    header = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode()
    msg = BytesParser(policy=HTTP).parsebytes(header + body)
    if not msg.is_multipart():
        raise WebError(HTTPStatus.BAD_REQUEST, "expected a multipart/form-data body")
    parts: dict[str, dict] = {}
    for part in msg.iter_parts():
        disposition = part.get("Content-Disposition", "")
        name_match = re.search(r'name="([^"]*)"', disposition)
        if not name_match:
            continue
        file_match = re.search(r'filename="([^"]*)"', disposition)
        payload = part.get_payload(decode=True)
        parts[name_match.group(1)] = {
            "filename": file_match.group(1) if file_match else None,
            "content": payload if payload is not None else b"",
        }
    return parts


def _safe_name(filename: str) -> str:
    """Reduce an uploaded filename to a safe basename (no path traversal)."""
    base = Path(filename).name
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base).strip("._") or "upload"
    return cleaned


# ---------------------------------------------------------------------------
# Pipeline orchestration (the work the UI buttons trigger)
# ---------------------------------------------------------------------------

def _run_detect_pipeline(
    state: AppState,
    video_part: dict | None,
    detector_name: str,
    *,
    log: list[str] | None = None,
    **detect_options,
) -> list[str]:
    """Save the uploaded video, then detect → cut → players with *detector_name*.

    Shared tail of every upload route: the manual (`/api/upload`) and rim
    (`/api/autolabel`) flows differ only in which detector + options they pass in.
    ``players`` failures (e.g. no motion on a synthetic clip) are non-fatal — the
    roster is an optional hint, not a gate on confirming clips.
    """
    if not video_part or not video_part["filename"]:
        raise WebError(HTTPStatus.BAD_REQUEST, "no video file in the upload")
    suffix = Path(video_part["filename"]).suffix.lower()
    if suffix and suffix not in _VIDEO_SUFFIXES:
        raise WebError(HTTPStatus.BAD_REQUEST, f"unsupported video type {suffix!r}")

    video_path = state.workdir / _safe_name(video_part["filename"])
    video_path.write_bytes(video_part["content"])
    state.video = video_path

    log = log if log is not None else []
    events = _capture(
        log, pipeline.detect, video_path, detector_name, state.workdir, **detect_options
    )
    log.append(f"detected {len(events)} candidate event(s)")
    clips = _capture(log, pipeline.cut, video_path, state.workdir)
    log.append(f"cut {len(clips)} clip(s)")
    try:
        _capture(log, pipeline.players_scan, video_path, state.workdir)
    except pipeline.PipelineError as exc:
        log.append(f"players: skipped ({exc})")
    return log


def _run_pipeline_upload(state: AppState, parts: dict[str, dict]) -> list[str]:
    """detect → cut → players for a freshly uploaded video. Returns log lines.

    The manual detector needs timestamps; the UI supplies them as pasted text or a
    dropped CSV/JSON.
    """
    timestamps_path = _materialize_timestamps(state.workdir, parts)
    if timestamps_path is None:
        raise WebError(
            HTTPStatus.BAD_REQUEST,
            "no timestamps — paste made-basket times (one per line, seconds or mm:ss) "
            "or drop a CSV/JSON",
        )
    return _run_detect_pipeline(
        state, parts.get("video"), "manual", timestamps=timestamps_path
    )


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

    # -- GET ----------------------------------------------------------------
    def do_GET(self) -> None:
        path = unquote(urlparse(self.path).path)
        try:
            if path == "/":
                self._send_file(INDEX_HTML, "text/html; charset=utf-8")
            elif path == "/api/state":
                with self.state.lock:
                    self._send_json(self.state.snapshot())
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
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type:
            raise WebError(HTTPStatus.BAD_REQUEST, "upload must be multipart/form-data")
        body = self._read_body()
        parts = _parse_multipart(body, content_type)
        with self.state.lock:
            _reset_workdir(self.state.workdir)
            log = _run_pipeline_upload(self.state, parts)
            snapshot = self.state.snapshot()
        snapshot["log"] = log
        self._send_json(snapshot)

    def _handle_autolabel(self) -> None:
        """Run the rim detector on the upload, using the browser-supplied ``rim`` box.

        No timestamps and no verify pass — the rim detector over-triggers by design
        (recall 1.0) and the Keep/Deny step is the filter.
        """
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type:
            raise WebError(
                HTTPStatus.BAD_REQUEST, "auto-label upload must be multipart/form-data"
            )
        parts = _parse_multipart(self._read_body(), content_type)
        rim_part = parts.get("rim")
        if not rim_part or not rim_part["content"].strip():
            raise WebError(HTTPStatus.BAD_REQUEST, "no rim box — supply rim=x,y,w,h")
        rim_spec = rim_part["content"].decode("utf-8", "replace").strip()
        with self.state.lock:
            _reset_workdir(self.state.workdir)
            try:
                log = _run_detect_pipeline(
                    self.state, parts.get("video"), "rim", rim=rim_spec, verify=False
                )
            except pipeline.PipelineError:
                raise WebError(
                    HTTPStatus.BAD_REQUEST,
                    "no makes found — adjust the rim box over the hoop and try again",
                )
            except DetectorError as exc:
                raise WebError(HTTPStatus.BAD_REQUEST, str(exc))
            snapshot = self.state.snapshot()
        snapshot["log"] = log
        self._send_json(snapshot)

    def _handle_confirm(self) -> None:
        data = self._read_json()
        keep = str(data.get("keep", "")).strip()
        if not keep:
            raise WebError(HTTPStatus.BAD_REQUEST, "no clips selected to confirm")
        with self.state.lock:
            log: list[str] = []
            _capture(log, pipeline.confirm, self.state.workdir, keep)
            snapshot = self.state.snapshot()
        snapshot["log"] = log
        self._send_json(snapshot)

    def _handle_assemble(self) -> None:
        with self.state.lock:
            out = self.state.workdir / "reel.mp4"
            log: list[str] = []
            _capture(log, pipeline.assemble, self.state.workdir, out)
            snapshot = self.state.snapshot()
        snapshot["log"] = log
        self._send_json(snapshot)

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
    for name in ("review", "confirmed", "players"):
        shutil.rmtree(workdir / name, ignore_errors=True)
    for name in ("candidates.json", "clips.json", "players.json", "ranking.json",
                 "review.html", "reel.mp4", "reel.concat.txt",
                 "labels.csv", "timestamps.csv", "timestamps.json"):
        with contextlib.suppress(FileNotFoundError):
            (workdir / name).unlink()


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
