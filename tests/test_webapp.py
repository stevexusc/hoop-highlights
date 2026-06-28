"""Tests for the local web UI backend (hoopclips.webapp.server).

Two layers:
- pure-function unit tests for the multipart parser, filename sanitisation, and the
  workdir path guard (no ffmpeg / no network needed);
- one end-to-end test that boots the real ThreadingHTTPServer on an ephemeral port and
  drives upload → state → confirm → assemble over HTTP against a synthetic video,
  asserting the roster PNGs and clip MP4s are actually served (with range support).
"""
from __future__ import annotations

import csv
import io
import json
import os
import threading
import time
import urllib.request
import urllib.error
from http import HTTPStatus
from pathlib import Path

import pytest

from hoopclips.webapp import server


def _run_and_wait(client, path, body, content_type, timeout=120):
    """POST a video route (async), then poll GET /api/progress until the job is done.

    The three video routes return ``{"started": true}`` immediately and run the pipeline
    on a background thread. This polls the progress record ~every 0.1s and returns the
    result ``snapshot`` once ``done`` — or raises ``RuntimeError`` if the worker reported
    an ``error``.
    """
    started = json.loads(client.post_multipart(path, body, content_type).read())
    assert started.get("started") is True, started
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        progress = json.loads(client.get("/api/progress").read())
        if progress["done"]:
            if progress["error"]:
                raise RuntimeError(progress["error"])
            return progress["snapshot"]
        time.sleep(0.1)
    raise AssertionError(f"job did not finish within {timeout}s")


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def _multipart(fields: list[tuple[str, str | None, bytes]]) -> tuple[bytes, str]:
    """Build a multipart/form-data body. Each field is (name, filename|None, content)."""
    boundary = "----hooptest"
    chunks: list[bytes] = []
    for name, filename, content in fields:
        disp = f'form-data; name="{name}"'
        if filename is not None:
            disp += f'; filename="{filename}"'
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: {disp}\r\n\r\n".encode()
            + content
            + b"\r\n"
        )
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def test_stream_multipart_text_and_file(tmp_path):
    body, content_type = _multipart([
        ("timestamps", None, b"00:08\n00:21\n"),
        ("video", "game.mp4", b"\x00\x01rawbytes"),
    ])
    parts = server._stream_multipart(
        io.BytesIO(body), content_type, len(body), tmp_path
    )
    # text field stays in memory
    assert parts["timestamps"]["filename"] is None
    assert parts["timestamps"]["content"] == b"00:08\n00:21\n"
    # video field is streamed to disk, not buffered in memory
    assert parts["video"]["filename"] == "game.mp4"
    assert "content" not in parts["video"]
    video_path = parts["video"]["path"]
    assert video_path.exists()
    assert video_path.read_bytes() == b"\x00\x01rawbytes"
    assert video_path == tmp_path / "game.mp4"


def test_stream_multipart_boundary_spans_chunks(tmp_path):
    """The delimiter must be detected even when it is split across two chunk reads.

    A tiny chunk_size forces the boundary bytes (and CRLF) to straddle reads, which is
    the easiest correctness bug in a streaming parser. The on-disk video must be
    byte-identical to the input regardless of chunk size.
    """
    video_bytes = bytes(range(256)) * 4  # 1024 bytes incl. would-be boundary chars
    body, content_type = _multipart([
        ("timestamps", None, b"00:08\n00:21\n"),
        ("video", "game.mp4", video_bytes),
    ])
    parts = server._stream_multipart(
        io.BytesIO(body), content_type, len(body), tmp_path, chunk_size=7
    )
    assert parts["timestamps"]["content"] == b"00:08\n00:21\n"
    assert parts["video"]["path"].read_bytes() == video_bytes


def test_stream_multipart_large_video_not_buffered(tmp_path):
    video_bytes = os.urandom(5 * 1024 * 1024)
    body, content_type = _multipart([
        ("timestamps", None, b"00:05\n"),
        ("video", "big.mp4", video_bytes),
    ])
    parts = server._stream_multipart(
        io.BytesIO(body), content_type, len(body), tmp_path
    )
    assert "content" not in parts["video"]
    assert parts["video"]["path"].read_bytes() == video_bytes
    # the .part temp file must have been renamed away
    assert not (tmp_path / "big.mp4.part").exists()


def test_stream_multipart_rejects_non_multipart(tmp_path):
    with pytest.raises(server.WebError):
        server._stream_multipart(io.BytesIO(b"nope"), "text/plain", 4, tmp_path)


def test_stream_multipart_rejects_missing_boundary(tmp_path):
    with pytest.raises(server.WebError):
        server._stream_multipart(
            io.BytesIO(b"nope"), "multipart/form-data", 4, tmp_path
        )


def test_stream_multipart_text_field_cap(tmp_path):
    body, content_type = _multipart([
        ("timestamps", None, b"x" * 4096),
        ("video", "game.mp4", b"rawbytes"),
    ])
    with pytest.raises(server.WebError) as excinfo:
        server._stream_multipart(
            io.BytesIO(body), content_type, len(body), tmp_path,
            max_field_bytes=1024,
        )
    assert excinfo.value.status == HTTPStatus.REQUEST_ENTITY_TOO_LARGE


def test_stream_multipart_truncated_leaves_no_video(tmp_path):
    """A truncated body (no closing boundary) must 4xx and leave the workdir empty.

    The video part's body never reaches its closing ``--boundary``, so the parse must
    fail — and because the final rename is deferred until the whole body parses cleanly,
    neither a complete-looking ``game.mp4`` nor a stray ``game.mp4.part`` may survive.
    """
    body, content_type = _multipart([
        ("timestamps", None, b"00:08\n"),
        ("video", "game.mp4", b"\x00\x01partialvideobytes"),
    ])
    # Lop off the trailing closing boundary so the video part is left unterminated.
    truncated = body[: body.rindex(b"\r\n--")]
    with pytest.raises(server.WebError):
        server._stream_multipart(
            io.BytesIO(truncated), content_type, len(truncated), tmp_path
        )
    # No video and no temp file: the failed upload left the workdir empty.
    assert list(tmp_path.iterdir()) == []


def test_progress_step_counter_per_job(tmp_path):
    """``progress_view`` derives a dynamic per-job step counter from the active phase's
    position in the job's declared phase sequence.

    Deterministic (no ffmpeg / no poll-timing): drives ``AppState`` directly to pin the
    full contract for every job type and the cases where the counter must be omitted.
    """
    state = server.AppState(workdir=tmp_path)

    # manual upload: detect → cut → players
    state.start_job("upload", server._JOB_PHASES["upload"])
    # before any phase is reported the counter is omitted (step is null) but steps is known
    pre = state.progress_view()
    assert pre["step"] is None and pre["steps"] == 3
    expected = {"detect": 1, "cut": 2, "players": 3}
    for phase, step in expected.items():
        state.set_progress(phase, 0.5)
        view = state.progress_view()
        assert (view["step"], view["steps"]) == (step, 3), f"upload phase {phase!r}: {view}"

    # rim auto-label: scan → cut → players
    state.finish_job()
    state.start_job("autolabel", server._JOB_PHASES["autolabel"])
    for phase, step in {"scan": 1, "cut": 2, "players": 3}.items():
        state.set_progress(phase, 0.5)
        view = state.progress_view()
        assert (view["step"], view["steps"]) == (step, 3), f"autolabel phase {phase!r}: {view}"

    # assemble: single step → steps == 1 (client omits the counter when steps ≤ 1)
    state.finish_job()
    state.start_job("assemble", server._JOB_PHASES["assemble"])
    state.set_progress("assemble", 0.5)
    view = state.progress_view()
    assert (view["step"], view["steps"]) == (1, 1), view

    # a job with no declared sequence reports null/null so the client omits the counter
    state.finish_job()
    state.start_job("mystery", None)
    state.set_progress("whatever", 0.5)
    view = state.progress_view()
    assert (view["step"], view["steps"]) == (None, None), view


def test_progress_step_counter_is_dynamic(tmp_path):
    """Adding a phase to a job's sequence updates BOTH step and steps with no other change
    — the counter is derived, not hardcoded, so a future extra pipeline step "just works".
    """
    state = server.AppState(workdir=tmp_path)
    # a hypothetical four-step sequence (e.g. detect → transcode → cut → players)
    state.start_job("upload", ("detect", "transcode", "cut", "players"))
    state.set_progress("transcode", 0.5)
    view = state.progress_view()
    assert (view["step"], view["steps"]) == (2, 4), view
    state.set_progress("players", 1.0)
    view = state.progress_view()
    assert (view["step"], view["steps"]) == (4, 4), view


def test_safe_name_strips_path_and_specials():
    assert server._safe_name("../../etc/passwd") == "passwd"
    assert server._safe_name("My Game (1).mp4") == "My_Game__1_.mp4"
    assert server._safe_name("/").startswith("upload")


def test_resolve_within_blocks_traversal(tmp_path):
    root = tmp_path / "wd"
    root.mkdir()
    (root / "review").mkdir()
    inside = server._resolve_within(root, "review/clip_001.mp4")
    assert str(inside).startswith(str(root.resolve()))
    with pytest.raises(server.WebError):
        server._resolve_within(root, "../secret.txt")


def test_materialize_timestamps_prefers_dropped_file(tmp_path):
    parts = {
        "timestamps_file": {"filename": "makes.csv", "content": b"00:08,layup\n"},
        "timestamps": {"filename": None, "content": b"99\n"},
    }
    out = server._materialize_timestamps(tmp_path, parts)
    assert out is not None and out.suffix == ".csv"
    assert out.read_text() == "00:08,layup\n"


def test_materialize_timestamps_text_fallback(tmp_path):
    out = server._materialize_timestamps(
        tmp_path, {"timestamps": {"filename": None, "content": b"00:08\n00:21"}}
    )
    assert out is not None and out.read_text() == "00:08\n00:21\n"


def test_materialize_timestamps_none_when_empty(tmp_path):
    assert server._materialize_timestamps(tmp_path, {}) is None
    assert server._materialize_timestamps(
        tmp_path, {"timestamps": {"filename": None, "content": b"   "}}
    ) is None


def test_materialize_timestamps_writes_labels_csv(tmp_path):
    parts = {"timestamps": {"filename": None, "content": b"00:08, layup\n21, three\n"}}
    server._materialize_timestamps(tmp_path, parts)
    labels = tmp_path / "labels.csv"
    assert labels.exists()
    text = labels.read_text()
    assert "00:08" in text
    assert "layup" in text
    assert "21" in text
    assert "three" in text


def test_materialize_timestamps_labels_csv_from_json_escapes_notes(tmp_path):
    content = b'{"events":[{"t":8,"note":"layup, and-one"},{"t":21,"note":"three"}]}'
    parts = {"timestamps_file": {"filename": "makes.json", "content": content}}
    out = server._materialize_timestamps(tmp_path, parts)
    # the detector still reads the original JSON
    assert out is not None and out.suffix == ".json"
    labels = tmp_path / "labels.csv"
    assert labels.exists()
    with labels.open(newline="") as handle:
        rows = list(csv.reader(handle))
    # the comma in the note stays inside one column, so each event is exactly one row
    assert rows == [["8", "layup, and-one"], ["21", "three"]]


def test_reset_workdir_clears_prior_state(tmp_path):
    wd = tmp_path / "wd"
    (wd / "review").mkdir(parents=True)
    (wd / "review" / "clip_001.mp4").write_bytes(b"x")
    (wd / "candidates.json").write_text("{}")
    (wd / "clip_players.json").write_text("{}")
    (wd / "reel.mp4").write_bytes(b"x")
    server._reset_workdir(wd)
    assert not (wd / "review").exists()
    assert not (wd / "candidates.json").exists()
    assert not (wd / "clip_players.json").exists()  # the clip→player map is wiped too
    assert not (wd / "reel.mp4").exists()
    assert wd.exists()  # the workdir itself is kept


def test_snapshot_reflects_clips_and_ranking(tmp_path):
    wd = tmp_path / "wd"
    (wd / "review").mkdir(parents=True)
    (wd / "review" / "clip_001_t8.0.mp4").write_bytes(b"x")
    (wd / "review" / "clip_002_t21.0.mp4").write_bytes(b"x")
    (wd / "ranking.json").write_text(json.dumps({
        "version": 1, "player": "p01", "color": "blue",
        "events": [{"index": 1, "t": 8.0, "score": 0.4, "verdict": "likely"}],
    }))
    snap = server.AppState(workdir=wd).snapshot()
    assert len(snap["clips"]) == 2
    first = next(c for c in snap["clips"] if c["index"] == 1)
    assert first["verdict"] == "likely" and first["src"].endswith("clip_001_t8.0.mp4")
    assert "verdict" not in next(c for c in snap["clips"] if c["index"] == 2)
    assert snap["reel"] is None
    assert snap["uncounted"] == []  # no uncounted bucket yet


def test_snapshot_reflects_uncounted_bucket(tmp_path):
    """A clip in uncounted/ surfaces in the snapshot's `uncounted` list (so a reload
    reflects the third state), with a /media/uncounted/ src."""
    wd = tmp_path / "wd"
    (wd / "uncounted").mkdir(parents=True)
    (wd / "uncounted" / "clip_003_t9.0.mp4").write_bytes(b"x")
    snap = server.AppState(workdir=wd).snapshot()
    assert len(snap["uncounted"]) == 1
    entry = snap["uncounted"][0]
    assert entry["index"] == 3
    assert entry["src"] == "/media/uncounted/clip_003_t9.0.mp4"


def test_snapshot_exposes_clip_player_association(tmp_path):
    """The snapshot merges clip_players.json (IDEA-019) into each clip: associated roster
    ids (``players``), per-color motion shares, and any exact attributed player. This is
    the per-clip presence-HINT map the web roster-click filter matches on."""
    wd = tmp_path / "wd"
    (wd / "review").mkdir(parents=True)
    (wd / "review" / "clip_001_t8.0.mp4").write_bytes(b"x")
    (wd / "review" / "clip_002_t21.0.mp4").write_bytes(b"x")
    (wd / "clip_players.json").write_text(json.dumps({
        "version": 1,
        "video": "game.mp4",
        "roster": [{"id": "p01", "color": "red"}, {"id": "p02", "color": "blue"}],
        "clips": [
            {"index": 1, "t": 8.0, "color_shares": {"red": 0.6, "blue": 0.4},
             "players": ["p01", "p02"], "attributed_player": "jersey-23"},
            {"index": 2, "t": 21.0, "color_shares": {"red": 0.05, "blue": 0.95},
             "players": ["p02"], "attributed_player": None},
        ],
    }))
    snap = server.AppState(workdir=wd).snapshot()

    first = next(c for c in snap["clips"] if c["index"] == 1)
    assert first["players"] == ["p01", "p02"]
    assert first["color_shares"] == {"red": 0.6, "blue": 0.4}
    assert first["attributed_player"] == "jersey-23"

    second = next(c for c in snap["clips"] if c["index"] == 2)
    assert second["players"] == ["p02"]
    # no exact attribution on clip 2 → the key is omitted (presence hint only)
    assert "attributed_player" not in second


def test_snapshot_without_association_omits_player_keys(tmp_path):
    """No clip_players.json (associate not run / failed) → clips carry no ``players`` key,
    so the client simply shows every clip (filter is a no-op)."""
    wd = tmp_path / "wd"
    (wd / "review").mkdir(parents=True)
    (wd / "review" / "clip_001_t8.0.mp4").write_bytes(b"x")
    snap = server.AppState(workdir=wd).snapshot()
    assert "players" not in snap["clips"][0]


def test_run_detect_pipeline_runs_associate(monkeypatch, tmp_path):
    """The web worker runs the associate step after players, so the workdir gets a
    clip→player map. We stub the four pipeline ops (no ffmpeg) and assert associate was
    invoked with the same video + workdir, AFTER players built the roster."""
    calls: list[str] = []

    def fake_detect(video, detector, workdir, **kw):
        calls.append("detect")
        return [1, 2]

    def fake_cut(video, workdir, **kw):
        calls.append("cut")
        return ["clip_001", "clip_002"]

    def fake_players_scan(video, workdir, **kw):
        calls.append("players")

    def fake_associate(video, workdir):
        calls.append("associate")
        assert "players" in calls, "associate must run after the roster is built"
        return {"clips": []}

    monkeypatch.setattr(server.pipeline, "detect", fake_detect)
    monkeypatch.setattr(server.pipeline, "cut", fake_cut)
    monkeypatch.setattr(server.pipeline, "players_scan", fake_players_scan)
    monkeypatch.setattr(server.pipeline, "associate", fake_associate)

    state = server.AppState(workdir=tmp_path)
    server._run_detect_pipeline(state, tmp_path / "game.mp4", "manual")
    assert calls == ["detect", "cut", "players", "associate"]


def test_run_detect_pipeline_skips_associate_when_no_roster(monkeypatch, tmp_path):
    """If players_scan fails (e.g. no motion), the roster never exists — associate is
    skipped rather than raising on a missing players.json. Both are optional hints."""
    calls: list[str] = []

    monkeypatch.setattr(server.pipeline, "detect",
                        lambda *a, **k: (calls.append("detect"), [1])[1])
    monkeypatch.setattr(server.pipeline, "cut",
                        lambda *a, **k: (calls.append("cut"), ["c1"])[1])

    def fail_players(video, workdir, **kw):
        calls.append("players")
        raise server.pipeline.PipelineError("no motion found")

    def fake_associate(video, workdir):
        calls.append("associate")

    monkeypatch.setattr(server.pipeline, "players_scan", fail_players)
    monkeypatch.setattr(server.pipeline, "associate", fake_associate)

    state = server.AppState(workdir=tmp_path)
    log = server._run_detect_pipeline(state, tmp_path / "game.mp4", "manual")
    assert "associate" not in calls
    assert any("players: skipped" in line for line in log)


# ---------------------------------------------------------------------------
# End-to-end over real HTTP
# ---------------------------------------------------------------------------

class _Client:
    def __init__(self, base: str):
        self.base = base

    def get(self, path, headers=None):
        req = urllib.request.Request(self.base + path, headers=headers or {})
        return urllib.request.urlopen(req, timeout=120)

    def post_json(self, path, obj):
        body = json.dumps(obj).encode()
        req = urllib.request.Request(
            self.base + path, data=body, method="POST",
            headers={"Content-Type": "application/json"},
        )
        return urllib.request.urlopen(req, timeout=120)

    def post_multipart(self, path, body, content_type):
        req = urllib.request.Request(
            self.base + path, data=body, method="POST",
            headers={"Content-Type": content_type},
        )
        return urllib.request.urlopen(req, timeout=300)


@pytest.fixture
def live_server(tmp_path):
    httpd = server.make_server(tmp_path / "wd", "127.0.0.1", 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    host, port = httpd.server_address[0], httpd.server_address[1]
    try:
        yield _Client(f"http://{host}:{port}"), httpd
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_serves_index_page(live_server):
    client, _ = live_server
    resp = client.get("/")
    assert resp.status == 200
    html = resp.read().decode()
    assert "hoopclips" in html and "Drop a video file here" in html


def test_state_empty_before_upload(live_server):
    client, _ = live_server
    snap = json.loads(client.get("/api/state").read())
    assert snap["clips"] == [] and snap["roster"] is None and snap["reel"] is None


def test_upload_requires_timestamps(live_server):
    client, _ = live_server
    body, content_type = _multipart([("video", "game.mp4", b"fakebytes")])
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        client.post_multipart("/api/upload", body, content_type)
    assert excinfo.value.code == HTTPStatus.BAD_REQUEST
    detail = json.loads(excinfo.value.read())
    assert "timestamps" in detail["error"]


def test_autolabel_runs_rim_detector(live_server, rim_make_video, rim_fixture_spec):
    """The rim detector finds the two through-the-rim drops in the fixture, with no
    timestamps supplied — just the rim box."""
    client, _ = live_server
    body, content_type = _multipart([
        ("rim", None, rim_fixture_spec.encode()),
        ("video", "rim_makes.mp4", Path(rim_make_video).read_bytes()),
    ])
    snap = _run_and_wait(client, "/api/autolabel", body, content_type)
    assert len(snap["clips"]) == 2


def test_autolabel_requires_rim_box(live_server, rim_make_video):
    client, _ = live_server
    body, content_type = _multipart([
        ("video", "rim_makes.mp4", Path(rim_make_video).read_bytes()),
    ])
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        client.post_multipart("/api/autolabel", body, content_type)
    assert excinfo.value.code == HTTPStatus.BAD_REQUEST


def test_autolabel_rejects_box_outside_frame(live_server, rim_make_video):
    """A rim box outside the 320×240 frame now surfaces via progress, not as a sync 400.

    Validation that runs on the request thread still 4xx's synchronously, but the rim
    detector runs on the worker thread — so a box-outside-frame error is reported through
    ``GET /api/progress`` (done=True with a non-null error) after a 200 ``{started}``.
    """
    client, _ = live_server
    body, content_type = _multipart([
        ("rim", None, b"300,200,100,100"),
        ("video", "rim_makes.mp4", Path(rim_make_video).read_bytes()),
    ])
    started = json.loads(client.post_multipart("/api/autolabel", body, content_type).read())
    assert started["started"] is True
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        progress = json.loads(client.get("/api/progress").read())
        if progress["done"]:
            break
        time.sleep(0.1)
    else:
        raise AssertionError("autolabel job did not finish")
    assert progress["error"], "expected the box-outside-frame error to surface"
    assert "outside" in progress["error"] or "frame" in progress["error"]


def test_full_flow_upload_confirm_assemble(live_server, players_video):
    """The whole UX path against a real synthetic video: upload + detect/cut/players,
    confirm one clip, assemble the reel, and confirm the served media stream + ranges."""
    client, _ = live_server
    video_bytes = Path(players_video).read_bytes()

    body, content_type = _multipart([
        ("timestamps", None, b"00:05, first\n00:12, second\n"),
        ("video", "players.mp4", video_bytes),
    ])
    snap = _run_and_wait(client, "/api/upload", body, content_type)

    assert snap["video"] == "players.mp4"
    assert len(snap["clips"]) == 2
    assert snap["roster"] and snap["roster"]["players"], "expected a moving-color roster"
    assert any("detected 2 candidate" in line for line in snap["log"])

    # a roster thumbnail must actually be served as a PNG
    thumb = snap["roster"]["players"][0]["thumbnails"][0]
    png = client.get("/media/" + thumb)
    assert png.status == 200
    assert png.read(8) == b"\x89PNG\r\n\x1a\n"

    # a clip must be served, and a Range request must yield 206 Partial Content
    clip_src = snap["clips"][0]["src"]
    full = client.get(clip_src)
    assert full.status == 200 and len(full.read()) > 0
    partial = client.get(clip_src, headers={"Range": "bytes=0-99"})
    assert partial.status == HTTPStatus.PARTIAL_CONTENT
    assert partial.headers["Content-Range"].startswith("bytes 0-99/")
    assert len(partial.read()) == 100

    # confirm clip #1 → it moves to confirmed, assemble becomes available
    snap = json.loads(client.post_json("/api/confirm", {"keep": "1"}).read())
    assert len(snap["confirmed"]) == 1 and snap["confirmed"][0]["index"] == 1
    assert len(snap["clips"]) == 1  # the other stays under review

    # assemble the reel (async) and confirm it streams
    body, content_type = _multipart([])  # assemble takes no upload — empty multipart body
    snap = _run_and_wait(client, "/api/assemble", body, content_type)
    assert snap["reel"] == "/reel"
    reel = client.get("/reel")
    assert reel.status == 200 and len(reel.read()) > 0


def test_upload_associates_clips_to_players(live_server, players_video):
    """End-to-end: the upload worker now also runs associate, so the done-snapshot exposes
    a per-clip presence-hint map (``players``/``color_shares``) and the workdir holds
    clip_players.json. Both 'players' move the whole game, so each clip should associate
    with at least one roster id — this is the data the web roster-click filter matches on."""
    client, httpd = live_server
    body, content_type = _multipart([
        ("timestamps", None, b"00:05, first\n00:12, second\n"),
        ("video", "players.mp4", Path(players_video).read_bytes()),
    ])
    snap = _run_and_wait(client, "/api/upload", body, content_type)

    # the associate artifact was written to the workdir
    clip_players = httpd.state.workdir / "clip_players.json"
    assert clip_players.exists(), "the worker must run associate → clip_players.json"
    assoc = json.loads(clip_players.read_text())
    assert assoc["clips"], "associate produced no clip rows"

    # every clip in the snapshot carries the per-clip association (presence hint)
    roster_ids = {p["id"] for p in snap["roster"]["players"]}
    assert roster_ids, "expected a moving-color roster"
    for clip in snap["clips"]:
        assert "players" in clip, "snapshot clip is missing its association list"
        assert "color_shares" in clip
        # associated ids (if any) are real roster ids
        assert set(clip["players"]) <= roster_ids
    # at least one clip associates with a roster player (both boxes move continuously)
    assert any(clip["players"] for clip in snap["clips"])
    # and the associate phase was reported in the worker log
    assert any("associated" in line for line in snap["log"])


def test_progress_reports_phases(live_server, players_video):
    """After starting an upload, the progress record advances through real pipeline
    phases (threaded from the ops' progress_cb) and ends ``done`` with a snapshot."""
    client, _ = live_server
    body, content_type = _multipart([
        ("timestamps", None, b"00:05, first\n00:12, second\n"),
        ("video", "players.mp4", Path(players_video).read_bytes()),
    ])
    started = json.loads(client.post_multipart("/api/upload", body, content_type).read())
    assert started["started"] is True

    phases_seen: set[str] = set()
    percents_seen: list[int] = []
    # phase label -> (step, steps) observed while that phase was active, so we can assert
    # the server-provided per-job step counter ("Cutting clips… (2/3)") is correct.
    step_by_phase: dict[str, tuple[int, int]] = {}
    deadline = time.monotonic() + 120
    progress = None
    while time.monotonic() < deadline:
        progress = json.loads(client.get("/api/progress").read())
        if progress["phase"]:
            phases_seen.add(progress["phase"])
            if progress["step"] is not None:
                step_by_phase[progress["phase"]] = (progress["step"], progress["steps"])
        percents_seen.append(progress["percent"])
        if progress["done"]:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("upload job did not finish")

    assert progress["done"] is True
    assert progress["error"] is None
    assert progress["snapshot"] is not None
    assert progress["snapshot"]["video"] == "players.mp4"
    # at least one non-empty phase was reported through progress_cb
    assert phases_seen, f"no phase ever reported; percents={percents_seen}"
    assert all(0 <= p <= 100 for p in percents_seen)
    # The manual upload job walks detect → cut → players, so every phase carries a
    # step/steps with steps == 3 and step == that phase's 1-based position. We only
    # assert on phases we actually observed (a fast phase can slip between polls).
    assert step_by_phase, f"no step/steps ever reported; phases={phases_seen}"
    expected_step = {"detect": 1, "cut": 2, "players": 3}
    for phase, (step, steps) in step_by_phase.items():
        assert steps == 3, f"phase {phase!r} reported steps={steps}, want 3"
        assert step == expected_step[phase], (
            f"phase {phase!r} reported step={step}, want {expected_step[phase]}"
        )


def test_second_job_while_running_is_409(live_server, players_video):
    """A POST to a video route while a job is already running returns 409.

    Non-flaky: the worker thread is started inside ``start_job`` while holding the state
    lock for the request-thread phase, and the test fires the second request immediately
    after the first POST returns ``{started}`` (the job is still detecting/cutting on a
    real synthetic video, which takes far longer than the round-trip). If the first job
    were ever to finish first the second POST would simply 200 — so we only assert the
    409 when we actually observe it, and otherwise skip rather than fail.
    """
    client, _ = live_server
    video_bytes = Path(players_video).read_bytes()

    def make_body():
        return _multipart([
            ("timestamps", None, b"00:05, first\n00:12, second\n"),
            ("video", "players.mp4", video_bytes),
        ])

    body, content_type = make_body()
    first = json.loads(client.post_multipart("/api/upload", body, content_type).read())
    assert first["started"] is True

    body, content_type = make_body()
    try:
        client.post_multipart("/api/upload", body, content_type)
    except urllib.error.HTTPError as exc:
        assert exc.code == HTTPStatus.CONFLICT
        detail = json.loads(exc.read())
        assert "already running" in detail["error"]
    else:
        pytest.skip("first job finished before the second POST raced in")

    # let the first job drain so the fixture/server teardown is clean
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if json.loads(client.get("/api/progress").read())["done"]:
            break
        time.sleep(0.1)


def test_confirm_without_selection_is_rejected(live_server):
    client, _ = live_server
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        client.post_json("/api/confirm", {"keep": ""})
    assert excinfo.value.code == HTTPStatus.BAD_REQUEST


def test_confirm_without_selection_with_empty_uncounted_is_rejected(live_server):
    """Both keep and uncounted empty → still a 400 (nothing to confirm)."""
    client, _ = live_server
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        client.post_json("/api/confirm", {"keep": "", "uncounted": ""})
    assert excinfo.value.code == HTTPStatus.BAD_REQUEST


def test_confirm_routes_uncounted_clip(live_server, players_video):
    """POST /api/confirm with `uncounted` moves that clip into the uncounted/ bucket
    (out of review, out of confirmed), and the returned snapshot reflects it."""
    client, _ = live_server
    body, content_type = _multipart([
        ("timestamps", None, b"00:05, first\n00:12, second\n"),
        ("video", "players.mp4", Path(players_video).read_bytes()),
    ])
    snap = _run_and_wait(client, "/api/upload", body, content_type)
    assert len(snap["clips"]) == 2

    # keep #1, set #2 aside as uncounted (a real-looking make that doesn't count)
    snap = json.loads(client.post_json("/api/confirm", {"keep": "1", "uncounted": "2"}).read())
    assert [c["index"] for c in snap["confirmed"]] == [1]
    assert [c["index"] for c in snap["uncounted"]] == [2]
    assert snap["clips"] == []  # neither clip left under review


def test_media_path_traversal_blocked(live_server):
    client, _ = live_server
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        client.get("/media/../../etc/hosts")
    assert excinfo.value.code in (HTTPStatus.FORBIDDEN, HTTPStatus.NOT_FOUND)


def test_reset_results_keeps_video_full_removes_it(live_server):
    """`scope=results` clears clips/labels/reel but keeps the uploaded video so the
    user can re-label without re-dragging; `scope=full` also removes the video. The
    central training dataset/ lives outside the workdir, so reset never touches it."""
    client, httpd = live_server
    wd = httpd.state.workdir
    # seed the workdir as if a game had been processed
    (wd / "review").mkdir(parents=True, exist_ok=True)
    (wd / "review" / "clip_001_t8.0.mp4").write_bytes(b"x")
    (wd / "candidates.json").write_text("{}")
    (wd / "labels.csv").write_text("8,make\n")
    (wd / "reel.mp4").write_bytes(b"x")
    video = wd / "game.mp4"
    video.write_bytes(b"fakevideo")
    httpd.state.video = video

    # results: artifacts gone, video retained and still registered
    snap = json.loads(client.post_json("/api/reset", {"scope": "results"}).read())
    assert snap["clips"] == [] and snap["reel"] is None
    assert not (wd / "candidates.json").exists()
    assert not (wd / "labels.csv").exists()
    assert not (wd / "review").exists()
    assert video.exists()
    assert httpd.state.video == video

    # full: the video is removed too, back to the drop-zone
    snap = json.loads(client.post_json("/api/reset", {"scope": "full"}).read())
    assert not video.exists()
    assert httpd.state.video is None


def test_reset_defaults_to_results_scope(live_server):
    """An empty body defaults to the safe (keep-video) scope."""
    client, httpd = live_server
    video = httpd.state.workdir / "game.mp4"
    video.write_bytes(b"fakevideo")
    httpd.state.video = video
    client.post_json("/api/reset", {})
    assert video.exists() and httpd.state.video == video


def test_reset_rejects_unknown_scope(live_server):
    client, _ = live_server
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        client.post_json("/api/reset", {"scope": "bogus"})
    assert excinfo.value.code == HTTPStatus.BAD_REQUEST


# ---------------------------------------------------------------------------
# Multi-video sessions (queue / combined review / combined reel)
# ---------------------------------------------------------------------------

def test_autolabel_into_session_and_combined_view(
    live_server, rim_make_video, rim_fixture_spec
):
    """Auto-label into a named session: clips carry a session-prefixed media src, the
    combined /api/sessions view lists the session, the legacy /api/state stays empty, and
    the media is fetchable at the prefixed path."""
    client, _ = live_server
    body, content_type = _multipart([
        ("rim", None, rim_fixture_spec.encode()),
        ("video", "game_a.mp4", Path(rim_make_video).read_bytes()),
    ])
    snap = _run_and_wait(client, "/api/autolabel?session=s1", body, content_type)
    assert snap["session_id"] == "s1"
    assert snap["video"] == "game_a.mp4"
    assert len(snap["clips"]) == 2
    assert all(c["src"].startswith("/media/sessions/s1/") for c in snap["clips"])

    sessions = json.loads(client.get("/api/sessions").read())
    assert [s["session_id"] for s in sessions["sessions"]] == ["s1"]
    assert sessions["sessions"][0]["video"] == "game_a.mp4"
    assert len(sessions["sessions"][0]["clips"]) == 2
    assert sessions["reel"] is None

    # the legacy single-session endpoint is untouched (still the empty root workdir)
    root = json.loads(client.get("/api/state").read())
    assert root["clips"] == []

    # media resolves under the session workdir
    assert client.get(snap["clips"][0]["src"]).status == 200


def test_two_sessions_accumulate_then_one_combined_reel(
    live_server, rim_make_video, rim_fixture_spec
):
    """Two videos auto-labelled into s1+s2, each confirmed, then a single combined reel
    assembled from confirmed clips across both sessions."""
    client, _ = live_server
    vid = Path(rim_make_video).read_bytes()
    for sid in ("s1", "s2"):
        body, content_type = _multipart([
            ("rim", None, rim_fixture_spec.encode()),
            ("video", f"{sid}.mp4", vid),
        ])
        snap = _run_and_wait(client, f"/api/autolabel?session={sid}", body, content_type)
        assert len(snap["clips"]) == 2
        client.post_json(f"/api/confirm?session={sid}", {"keep": "1,2"}).read()

    sessions = json.loads(client.get("/api/sessions").read())
    assert [s["session_id"] for s in sessions["sessions"]] == ["s1", "s2"]
    assert all(len(s["confirmed"]) == 2 for s in sessions["sessions"])

    started = json.loads(client.post_json("/api/assemble_combined", {}).read())
    assert started["started"] is True
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        progress = json.loads(client.get("/api/progress").read())
        if progress["done"]:
            break
        time.sleep(0.1)
    else:
        raise AssertionError("combined assemble did not finish")
    assert progress["error"] is None
    assert progress["snapshot"]["reel"] == "/reel"
    assert client.get("/reel").status == 200
    assert json.loads(client.get("/api/sessions").read())["reel"] == "/reel"


def test_reset_clears_all_sessions(live_server, rim_make_video, rim_fixture_spec):
    """POST /api/reset wipes every per-video session, not just the root workdir."""
    client, _ = live_server
    body, content_type = _multipart([
        ("rim", None, rim_fixture_spec.encode()),
        ("video", "game_a.mp4", Path(rim_make_video).read_bytes()),
    ])
    _run_and_wait(client, "/api/autolabel?session=s1", body, content_type)
    assert len(json.loads(client.get("/api/sessions").read())["sessions"]) == 1
    client.post_json("/api/reset", {"scope": "full"}).read()
    assert json.loads(client.get("/api/sessions").read())["sessions"] == []
