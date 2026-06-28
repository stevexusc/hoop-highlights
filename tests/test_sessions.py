"""Unit tests for the multi-video session layer (server-side, no ffmpeg).

The pure helpers — session-id validation, workdir resolution, session listing order,
``build_snapshot`` media prefixing, and ``pipeline.assemble_many``'s empty guard — are
tested here. The live HTTP round-trip (auto-label into a session, combined view, combined
reel) lives in test_webapp.py alongside the HTTP harness and video fixtures.
"""
from http import HTTPStatus

import pytest

from hoopclips import pipeline
from hoopclips.webapp import server


# --- _safe_session ---------------------------------------------------------

def test_safe_session_accepts_simple_ids():
    assert server._safe_session("s1") == "s1"
    assert server._safe_session("game-A_2") == "game-A_2"


def test_safe_session_blank_is_root():
    assert server._safe_session(None) is None
    assert server._safe_session("") is None
    assert server._safe_session("   ") is None


@pytest.mark.parametrize("bad", ["../x", "a/b", "s 1", "s.1", "s/../../etc", "s*"])
def test_safe_session_rejects_pathy_ids(bad):
    with pytest.raises(server.WebError) as exc:
        server._safe_session(bad)
    assert exc.value.status == HTTPStatus.BAD_REQUEST


# --- _session_dir / _list_session_dirs -------------------------------------

def test_session_dir_root_vs_session(tmp_path):
    assert server._session_dir(tmp_path, None) == tmp_path
    assert server._session_dir(tmp_path, "s1") == tmp_path / "sessions" / "s1"


def test_list_session_dirs_natural_order(tmp_path):
    for name in ("s2", "s10", "s1"):
        (tmp_path / "sessions" / name).mkdir(parents=True)
    (tmp_path / "sessions" / "note.txt").write_text("x")  # non-dir is ignored
    assert [d.name for d in server._list_session_dirs(tmp_path)] == ["s1", "s2", "s10"]


def test_list_session_dirs_empty_when_no_sessions(tmp_path):
    assert server._list_session_dirs(tmp_path) == []


# --- build_snapshot --------------------------------------------------------

def test_build_snapshot_prefixes_media_and_reads_source(tmp_path):
    wd = tmp_path / "sessions" / "s3"
    (wd / "review").mkdir(parents=True)
    (wd / "review" / "clip_001_t5.0.mp4").write_bytes(b"x")
    (wd / "source.txt").write_text("game_a.mp4")
    snap = server.build_snapshot(wd, media_base="/media/sessions/s3")
    assert snap["video"] == "game_a.mp4"
    assert len(snap["clips"]) == 1
    assert snap["clips"][0]["src"] == "/media/sessions/s3/review/clip_001_t5.0.mp4"


def test_build_snapshot_default_media_base_is_legacy(tmp_path):
    (tmp_path / "review").mkdir()
    (tmp_path / "review" / "clip_002_t9.0.mp4").write_bytes(b"x")
    snap = server.build_snapshot(tmp_path)
    assert snap["clips"][0]["src"] == "/media/review/clip_002_t9.0.mp4"
    assert snap["video"] is None  # no source.txt and no explicit video_name


def test_build_snapshot_tolerates_malformed_json(tmp_path):
    """A partial/malformed players.json or ranking.json (e.g. read mid-write by a poll)
    must degrade to empty, not raise — otherwise /api/state would 500 and leak repr(exc)."""
    (tmp_path / "review").mkdir()
    (tmp_path / "review" / "clip_001_t1.0.mp4").write_bytes(b"x")
    (tmp_path / "players.json").write_text("{ not json")
    (tmp_path / "ranking.json").write_text('{"events": [')  # truncated mid-write
    snap = server.build_snapshot(tmp_path)  # must not raise
    assert snap["roster"] is None
    assert len(snap["clips"]) == 1


# --- pipeline.assemble_many ------------------------------------------------

def test_assemble_many_no_clips_raises(tmp_path):
    s1 = tmp_path / "sessions" / "s1"
    (s1 / "confirmed").mkdir(parents=True)  # exists but empty
    with pytest.raises(pipeline.PipelineError) as exc:
        pipeline.assemble_many([s1], tmp_path / "reel.mp4")
    assert "confirmed" in str(exc.value)
