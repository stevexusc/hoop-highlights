"""Tests for video_signature, save_events video param, and load_video."""
import json
from pathlib import Path

import pytest

from hoopclips.events import CandidateEvent, load_events, load_video, save_events, video_signature


def test_video_signature_keys(tmp_path: Path) -> None:
    """video_signature returns a dict with name, size, mtime_ns matching path.stat()."""
    f = tmp_path / "game.mp4"
    f.write_bytes(b"x" * 42)
    sig = video_signature(f)
    stat = f.stat()
    assert sig == {"name": "game.mp4", "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


def test_save_and_load_video_roundtrip(tmp_path: Path) -> None:
    """save_events with video=... then load_video returns the same dict."""
    p = tmp_path / "candidates.json"
    video_meta = {"name": "g.mp4", "size": 10, "mtime_ns": 5}
    save_events([CandidateEvent(t=1.0)], p, video=video_meta)
    assert load_video(p) == video_meta


def test_load_events_unaffected_by_video(tmp_path: Path) -> None:
    """load_events still returns events when video key is present."""
    p = tmp_path / "candidates.json"
    video_meta = {"name": "g.mp4", "size": 10, "mtime_ns": 5}
    save_events([CandidateEvent(t=1.0)], p, video=video_meta)
    events = load_events(p)
    assert len(events) == 1
    assert events[0].t == 1.0


def test_video_key_omitted_when_not_provided(tmp_path: Path) -> None:
    """save_events without video omits the key entirely; load_video returns None."""
    p = tmp_path / "candidates.json"
    save_events([CandidateEvent(t=2.0)], p, video=None)
    assert load_video(p) is None
    raw = json.loads(p.read_text())
    assert "video" not in raw


def test_video_key_written_to_json(tmp_path: Path) -> None:
    """The JSON on disk actually contains the video key."""
    p = tmp_path / "candidates.json"
    video_meta = {"name": "g.mp4", "size": 10, "mtime_ns": 5}
    save_events([CandidateEvent(t=1.0)], p, video=video_meta)
    raw = json.loads(p.read_text())
    assert raw["video"] == video_meta
    assert raw["version"] == 1
