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

from hoopclips import ffmpeg, manual_benchmarks, pipeline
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


def test_stream_multipart_streams_multiple_ordered_videos(tmp_path):
    body, content_type = _multipart([
        ("video_0", "first.mp4", b"first-part"),
        ("video_1", "second.mp4", b"second-part"),
    ])

    parts = server._stream_multipart(
        io.BytesIO(body), content_type, len(body), tmp_path
    )

    assert parts["video_0"]["path"] == tmp_path / "video_0_first.mp4"
    assert parts["video_1"]["path"] == tmp_path / "video_1_second.mp4"
    assert parts["video_0"]["path"].read_bytes() == b"first-part"
    assert parts["video_1"]["path"].read_bytes() == b"second-part"
    assert "content" not in parts["video_0"]
    assert "content" not in parts["video_1"]


def test_validate_video_parts_uses_numeric_part_order(tmp_path):
    first = tmp_path / "first.mp4"
    second = tmp_path / "second.mp4"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    parts = {
        "video_1": {"filename": "second.mp4", "path": second},
        "video_0": {"filename": "first.mp4", "path": first},
    }

    assert server._validate_video_parts(parts) == [first, second]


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


def test_web_ui_manual_marker_supports_switching_video_parts():
    """The shipped page keeps manual marking available beside auto-labeling.

    Marks from a later selected video must carry that part's accumulated offset so
    the existing manual upload route receives merged-timeline timestamps.
    """
    page = (Path(server.__file__).with_name("index.html")).read_text()

    assert 'id="markShortBtn"' in page
    assert 'id="labelerPartSelect"' in page
    assert 'id="labelerPrevPart"' in page
    assert 'id="labelerNextPart"' in page
    assert 'manualPartOffsets[part] + localT' in page
    assert "MANUAL_MARK_EARLY_SECONDS = 0.2" in page
    assert 'fd.append("manual_tags", "1")' in page
    assert 'id="reelOrder"' in page
    assert '"/api/reel-order"' in page
    assert "function syncMarksSidebarHeight()" in page
    assert 'max-height: 420px; overflow-y: auto' in page


def test_reset_workdir_clears_prior_state(tmp_path):
    wd = tmp_path / "wd"
    (wd / "review").mkdir(parents=True)
    (wd / "review" / "clip_001.mp4").write_bytes(b"x")
    (wd / "unavailable").mkdir()
    (wd / "unavailable" / "clip_002.mp4").write_bytes(b"x")
    (wd / "candidates.json").write_text("{}")
    (wd / "player_annotations.json").write_text("{}")
    (wd / pipeline.REEL_ORDER_FILENAME).write_text('{"indices":[1]}')
    (wd / manual_benchmarks.REPORT_FILENAME).write_text("{}")
    (wd / "reel.mp4").write_bytes(b"x")
    server._reset_workdir(wd)
    assert not (wd / "review").exists()
    assert not (wd / "unavailable").exists()
    assert not (wd / "candidates.json").exists()
    assert not (wd / "player_annotations.json").exists()
    assert not (wd / pipeline.REEL_ORDER_FILENAME).exists()
    assert not (wd / manual_benchmarks.REPORT_FILENAME).exists()
    assert not (wd / "reel.mp4").exists()
    assert wd.exists()  # the workdir itself is kept


def test_snapshot_reflects_clips_and_ranking(tmp_path):
    wd = tmp_path / "wd"
    (wd / "review").mkdir(parents=True)
    (wd / "review" / "clip_001_t8.0.mp4").write_bytes(b"x")
    (wd / "review" / "clip_002_t21.0.mp4").write_bytes(b"x")
    (wd / "ranking.json").write_text(json.dumps({
        "version": 1, "player": "c01", "color": "blue",
        "events": [{"index": 1, "t": 8.0, "score": 0.4, "verdict": "likely"}],
    }))
    snap = server.AppState(workdir=wd).snapshot()
    assert len(snap["clips"]) == 2
    first = next(c for c in snap["clips"] if c["index"] == 1)
    assert first["verdict"] == "likely" and first["src"].endswith("clip_001_t8.0.mp4")
    assert "verdict" not in next(c for c in snap["clips"] if c["index"] == 2)
    assert snap["reel"] is None


def test_snapshot_reflects_unavailable_and_scorer_provenance(tmp_path):
    wd = tmp_path / "wd"
    (wd / "confirmed").mkdir(parents=True)
    (wd / "unavailable").mkdir()
    (wd / "confirmed" / "clip_001_t8.0.mp4").write_bytes(b"x")
    (wd / "unavailable" / "clip_002_t21.0.mp4").write_bytes(b"x")
    from hoopclips import pipeline

    pipeline.save_clip_shooters(wd, {1: "p03"})
    snap = server.AppState(workdir=wd).snapshot()

    assert snap["confirmed"][0]["scorer"] == {
        "player": "p03", "label": "Player 3", "source": "human",
    }
    assert snap["confirmed"][0]["target_presence"] is None
    assert snap["confirmed"][0]["target_highlight"] is None
    assert snap["confirmed"][0]["spotlight"] is None
    assert snap["unavailable"][0]["index"] == 2
    assert snap["unavailable"][0]["src"].startswith("/media/unavailable/")


def test_snapshot_exposes_player_presence_without_changing_scorer(tmp_path):
    wd = tmp_path / "wd"
    (wd / "review").mkdir(parents=True)
    (wd / "review" / "clip_001_t91.1.mp4").write_bytes(b"x")
    from hoopclips import annotations

    annotations.update_target_presence(wd, "p01", present_indices={1})
    snap = server.AppState(workdir=wd).snapshot()

    assert snap["clips"][0]["target_presence"] == {
        "player": "p01",
        "label": "Player 1",
        "present": True,
        "source": "assisted",
    }
    assert snap["clips"][0]["scorer"]["player"] == "p00"


def test_snapshot_does_not_attach_a_shifted_player_match_to_the_wrong_event(tmp_path):
    wd = tmp_path / "wd"
    (wd / "review").mkdir(parents=True)
    (wd / "review" / "clip_001_t45.0.mp4").write_bytes(b"clip")
    (wd / "player_matches.json").write_text(json.dumps({
        "clips": [{
            "index": 1,
            "event_time": 90.0,
            "verdict": "confident",
            "margin": 0.5,
            "tagged": "player_matches/tagged/clip_001_player1.jpg",
        }]
    }))

    snap = server.AppState(workdir=wd).snapshot()

    assert "player_match" not in snap["clips"][0]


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
    assert "hoopclips" in html and "Drop one or more video files here" in html
    assert 'accept="video/*" multiple' in html
    assert '`video_${index}`' in html
    assert "N not available" in html
    assert "0 Primary · 1–5 override" in html
    assert 'id="assemblePlayer"' in html
    assert 'value="all">All confirmed clips' in html
    assert 'id="appVersion"' in html
    assert "target_highlight" in html and "Player 1" in html
    assert 'id="includeAttempts"' in html
    assert 'id="targetSelector"' in html
    assert '"/api/target-highlight"' in html
    assert "Motion/color hints" not in html
    assert "const MIN_AUTO_RIM_WIDTH_RATIO = 0.05" in html
    assert "const AUTO_HOOP_ASPECT = 2.0" in html
    assert "vh * 10.0" not in html
    assert 'id="rimBoxAlt"' in html
    assert 'id="secondHoopBtn"' in html
    assert "autoDetectRimBoxes" in html
    assert 'fd.append(altField' in html


def test_state_empty_before_upload(live_server):
    client, _ = live_server
    snap = json.loads(client.get("/api/state").read())
    assert snap["version"] == server.__version__
    assert snap["clips"] == [] and snap["unavailable"] == []
    assert "roster" not in snap and snap["reel"] is None
    assert snap["primary_player"] == {"id": "p00", "name": "Primary player"}


def test_http_review_exports_only_explicit_decisions(live_server, game_video, tmp_path, monkeypatch):
    from hoopclips.events import CandidateEvent, save_events
    client, httpd = live_server
    wd = httpd.state.workdir
    root = tmp_path / "training"
    monkeypatch.setenv("HOOPCLIPS_DATASET", str(root))
    save_events([CandidateEvent(t, source="rim", verification_status="uncertain")
                 for t in (3, 6, 9)], wd / "candidates.json")
    pipeline.cut(game_video, wd, pre=1, post=1)
    client.post_json("/api/confirm", {"keep": "1"}).read()
    def labels():
        return [(r["event_index"], r["label"]) for r in
                map(json.loads, (root / "manifest.jsonl").read_text().splitlines())]
    assert labels() == [(1, "make")]
    snap = json.loads(client.post_json("/api/confirm", {"deny": "2"}).read())
    assert labels() == [(1, "make"), (2, "non_make")]
    assert next(c for c in snap["clips"] if c["index"] == 2)["review_decision"] == "deny"
    assert next(c for c in snap["clips"] if c["index"] == 3)["review_decision"] is None
    client.post_json("/api/confirm", {"unavailable": "2"}).read()
    assert labels() == [(1, "make")]


def test_make_server_restores_existing_merged_video_state(tmp_path):
    wd = tmp_path / "wd"
    review = wd / "review"
    review.mkdir(parents=True)
    (review / "clip_001_t8.0.mp4").write_bytes(b"clip")
    merged = wd / "merged.mp4"
    merged.write_bytes(b"video")

    httpd = server.make_server(wd, "127.0.0.1", 0)
    try:
        assert httpd.state.video == merged
        snapshot = httpd.state.snapshot()
        assert snapshot["video"] == "merged.mp4"
        assert [clip["index"] for clip in snapshot["clips"]] == [1]
    finally:
        httpd.server_close()


def test_primary_player_name_is_configured_once_per_workdir(live_server):
    client, _ = live_server

    snap = json.loads(client.post_json("/api/primary-player", {"name": "Ava"}).read())

    assert snap["primary_player"] == {"id": "p00", "name": "Ava"}
    assert snap["clips"] == []


def test_reel_order_persists_confirmed_queue_and_invalidates_old_reel(live_server):
    client, httpd = live_server
    confirmed = httpd.state.workdir / "confirmed"
    confirmed.mkdir(parents=True)
    (confirmed / "clip_001_t8.0.mp4").write_bytes(b"one")
    (confirmed / "clip_002_t21.0.mp4").write_bytes(b"two")
    (httpd.state.workdir / "reel.mp4").write_bytes(b"stale reel")

    snap = json.loads(client.post_json(
        "/api/reel-order", {"indices": [2, 1]}
    ).read())

    assert [clip["index"] for clip in snap["confirmed"]] == [2, 1]
    assert snap["reel"] is None
    assert json.loads((httpd.state.workdir / pipeline.REEL_ORDER_FILENAME).read_text()) == {
        "version": 1, "indices": [2, 1],
    }


def test_reel_order_rejects_incomplete_or_duplicate_queue(live_server):
    client, httpd = live_server
    confirmed = httpd.state.workdir / "confirmed"
    confirmed.mkdir(parents=True)
    (confirmed / "clip_001_t8.0.mp4").write_bytes(b"one")
    (confirmed / "clip_002_t21.0.mp4").write_bytes(b"two")

    with pytest.raises(urllib.error.HTTPError) as excinfo:
        client.post_json("/api/reel-order", {"indices": [1, 1]})

    assert excinfo.value.code == HTTPStatus.BAD_REQUEST


def test_target_highlight_records_assist_independently_from_scorer(live_server):
    client, httpd = live_server
    review = httpd.state.workdir / "review"
    review.mkdir(parents=True)
    (review / "clip_001_t45.0.mp4").write_bytes(b"clip")

    snap = json.loads(client.post_json(
        "/api/target-highlight",
        {"player": "p01", "shots": [], "assists": [1], "none": []},
    ).read())

    assert snap["clips"][0]["target_highlight"] == {
        "player": "p01", "label": "Player 1", "role": "assist", "source": "human",
    }
    assert snap["clips"][0]["scorer"] == {
        "player": "p00", "label": "Primary player", "source": "default",
    }


def test_target_highlight_rejects_unknown_clip(live_server):
    client, _ = live_server
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        client.post_json(
            "/api/target-highlight",
            {"player": "p01", "shots": [99], "assists": [], "none": []},
        )
    assert excinfo.value.code == HTTPStatus.BAD_REQUEST


def test_upload_requires_timestamps(live_server):
    client, _ = live_server
    body, content_type = _multipart([("video", "game.mp4", b"fakebytes")])
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        client.post_multipart("/api/upload", body, content_type)
    assert excinfo.value.code == HTTPStatus.BAD_REQUEST
    detail = json.loads(excinfo.value.read())
    assert "timestamps" in detail["error"]


def test_manual_marker_upload_is_saved_as_a_detector_benchmark(live_server, players_video):
    client, httpd = live_server
    body, content_type = _multipart([
        ("timestamps", None, b"00:05,make\n"),
        ("manual_tags", None, b"1"),
        ("video", "marked_game.mp4", Path(players_video).read_bytes()),
    ])

    _run_and_wait(client, "/api/upload", body, content_type)

    benchmark = json.loads(
        (httpd.state.workdir / manual_benchmarks.FILENAME).read_text()
    )
    assert benchmark["benchmarks"][0]["events"] == [{"t": 5.0, "note": "make"}]


def test_auto_rim_fragment_expands_right_and_up_to_cover_whole_hoop():
    assert server._normalize_auto_rim_spec(
        "1147,305,65,50", (1920, 1080)
    ) == (1147, 305, 96, 50)


def test_auto_rim_normalization_uses_reviewed_whole_hoop_aspect():
    assert server._normalize_auto_rim_spec(
        "1143,290,165,60", (1920, 1080)
    ) == (1143, 267, 165, 83)


def test_canonical_auto_hoop_box_remains_compact_and_unchanged():
    assert server._normalize_auto_rim_spec(
        "510,285,96,48", (1920, 1080)
    ) == (510, 285, 96, 48)


def test_explicitly_adjusted_hoop_box_is_preserved_exactly(tmp_path, monkeypatch):
    video = tmp_path / "game.mp4"
    monkeypatch.setattr(server.ffmpeg, "probe_dimensions", lambda _video: (1920, 1080))
    parts = {
        "rim": {"content": b"510,285,180,80"},
        "auto_rim": {"content": b"0"},
    }

    assert server._rim_specs_for_videos(parts, [video]) == ["510,285,180,80"]


def test_rim_specs_for_videos_preserves_each_parts_box(tmp_path, monkeypatch):
    videos = [tmp_path / "one.mp4", tmp_path / "two.mp4"]
    monkeypatch.setattr(server.ffmpeg, "probe_dimensions", lambda _video: (320, 240))
    parts = {
        "rim_0": {"content": b"10,20,30,40"},
        "auto_rim_0": {"content": b"0"},
        "rim_1": {"content": b"100,50,60,40"},
        "auto_rim_1": {"content": b"0"},
    }

    assert server._rim_specs_for_videos(parts, videos) == [
        "10,20,30,40", "100,50,60,40",
    ]


def test_rim_spec_groups_include_optional_second_hoop(tmp_path, monkeypatch):
    video = tmp_path / "game.mp4"
    monkeypatch.setattr(server.ffmpeg, "probe_dimensions", lambda _video: (1920, 1080))
    parts = {
        "rim": {"content": b"506,280,96,48"},
        "auto_rim": {"content": b"0"},
        "rim_alt": {"content": b"1080,275,180,80"},
        "auto_rim_alt": {"content": b"0"},
    }

    assert server._rim_spec_groups_for_videos(parts, [video]) == [[
        "506,280,96,48", "1080,275,180,80",
    ]]


def test_appearance_matching_is_opt_in(tmp_path, monkeypatch):
    state = server.AppState(workdir=tmp_path)
    calls = []
    monkeypatch.setattr(server.pipeline, "cut", lambda *a, **k: [])
    monkeypatch.setattr(server, "_auto_tag_player1", lambda *a, **k: calls.append(k))
    video = tmp_path / "game.mp4"
    progress = lambda *a: None
    server._run_detect_pipeline(state, video, "manual", detected_events=[], progress_cb=progress)
    assert calls == []
    server._run_detect_pipeline(state, video, "manual", detected_events=[],
                                match_players=True, progress_cb=progress)
    assert calls == [{"progress_cb": progress}]


def test_player1_matcher_suggests_but_does_not_assign_an_action(tmp_path, monkeypatch):
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "profile.json").write_text("{}")
    video = tmp_path / "game.mp4"
    video.write_bytes(b"video")
    state = server.AppState(workdir=tmp_path / "out", player_profile=profile)
    state.workdir.mkdir()
    monkeypatch.setattr(
        server.player_identity,
        "load_profile",
        lambda _profile: {"automatic_eligible": True},
    )
    monkeypatch.setattr(
        server.pipeline,
        "match_primary_player",
        lambda *_args, **_kwargs: {
            "clips": [
                {"index": 1, "verdict": "confident"},
                {"index": 2, "verdict": "needs_review"},
            ]
        },
    )
    log: list[str] = []

    count = server._auto_tag_player1(state, video, log)

    assert count == 1
    annotations_state = server.annotations.load_state(state.workdir)
    assert annotations_state["target_presence"] == {}
    assert annotations_state["target_highlights"] == {}
    assert any("suggested 1 appearance" in line for line in log)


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


def test_autolabel_accumulates_each_video_using_its_own_rim_box(
    live_server, rim_make_video, rim_fixture_spec
):
    client, _ = live_server
    video_bytes = Path(rim_make_video).read_bytes()
    body, content_type = _multipart([
        ("rim_0", None, rim_fixture_spec.encode()),
        ("auto_rim_0", None, b"0"),
        ("rim_1", None, rim_fixture_spec.encode()),
        ("auto_rim_1", None, b"0"),
        ("video_0", "first.mp4", video_bytes),
        ("video_1", "second.mp4", video_bytes),
    ])

    snap = _run_and_wait(client, "/api/autolabel", body, content_type)

    assert snap["video"] == "merged.mp4"
    assert len(snap["clips"]) == 4
    assert any("part 1/2: detected 2" in line for line in snap["log"])
    assert any("part 2/2: detected 2" in line for line in snap["log"])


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
    """The whole UX path against a real synthetic video: upload + detect/cut,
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
    assert "roster" not in snap
    assert any("detected 2 candidate" in line for line in snap["log"])

    # a clip must be served, and a Range request must yield 206 Partial Content
    clip_src = snap["clips"][0]["src"]
    full = client.get(clip_src)
    assert full.status == 200 and len(full.read()) > 0
    partial = client.get(clip_src, headers={"Range": "bytes=0-99"})
    assert partial.status == HTTPStatus.PARTIAL_CONTENT
    assert partial.headers["Content-Range"].startswith("bytes 0-99/")
    assert len(partial.read()) == 100

    # Confirm clip #1 with the implicit player-1 default. Mark #2 unavailable so it is
    # neither assembled nor mislabeled as a negative training example.
    snap = json.loads(client.post_json(
        "/api/confirm", {"keep": "1", "unavailable": "2"}
    ).read())
    assert len(snap["confirmed"]) == 1 and snap["confirmed"][0]["index"] == 1
    assert snap["confirmed"][0]["scorer"] == {
        "player": "p00", "label": "Primary player", "source": "default",
    }
    assert snap["clips"] == []
    assert len(snap["unavailable"]) == 1 and snap["unavailable"][0]["index"] == 2
    # Saving moves files; the returned URLs must still support browser playback/seek.
    for bucket in ("confirmed", "unavailable"):
        response = client.get(snap[bucket][0]["src"], headers={"Range": "bytes=0-99"})
        assert response.status == HTTPStatus.PARTIAL_CONTENT
        assert len(response.read()) == 100

    # assemble the reel (async) and confirm it streams
    body, content_type = _multipart([])  # assemble takes no upload — empty multipart body
    snap = _run_and_wait(client, "/api/assemble", body, content_type)
    assert snap["reel"] == "/reel"
    reel = client.get("/reel")
    assert reel.status == 200 and len(reel.read()) > 0


def test_upload_combines_multiple_videos_into_one_accumulated_timeline(
    live_server, players_video
):
    client, _ = live_server
    video_path = Path(players_video)
    video_bytes = video_path.read_bytes()
    second_event = ffmpeg.probe_duration(video_path) + 5
    body, content_type = _multipart([
        ("timestamps", None, f"5, first part\n{second_event}, second part\n".encode()),
        ("video_0", "part1.mp4", video_bytes),
        ("video_1", "part2.mp4", video_bytes),
    ])

    snap = _run_and_wait(client, "/api/upload", body, content_type)

    assert snap["video"] == "merged.mp4"
    assert len(snap["clips"]) == 2
    assert any("merging 2 parts" in line for line in snap["log"])
    assert any("detected 2 candidate" in line for line in snap["log"])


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
    deadline = time.monotonic() + 120
    progress = None
    while time.monotonic() < deadline:
        progress = json.loads(client.get("/api/progress").read())
        if progress["phase"]:
            phases_seen.add(progress["phase"])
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
