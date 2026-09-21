"""Test that pipeline.cut writes clips.json with event offset metadata."""
from __future__ import annotations

import json

from hoopclips.events import CandidateEvent, save_events
from hoopclips.pipeline import cut


def test_cut_default_keeps_four_seconds_after_an_early_event(game_video, tmp_path):
    save_events([CandidateEvent(t=5.0, source="rim")], tmp_path / "candidates.json")

    cut(game_video, tmp_path)

    clip = json.loads((tmp_path / "clips.json").read_text())["clips"][0]
    assert clip["pre"] == 4.0
    assert clip["post"] == 4.0


def test_cut_writes_clips_json(game_video, tmp_path):
    """cut() must write workdir/clips.json mapping each clip to its source event.

    `game_video` is the shared 12-second synthetic fixture from tests/conftest.py
    (session-scoped, skips when ffmpeg is absent).
    """
    # Arrange: two events within the 12s video (pre=8, post=4 → both fit)
    events = [CandidateEvent(t=2.0, source="stub"), CandidateEvent(t=5.0, source="stub")]
    save_events(events, tmp_path / "candidates.json")
    (tmp_path / "review").mkdir()
    stale = tmp_path / "review" / "clip_999_t999.0.mp4"
    stale.write_bytes(b"stale")

    pre, post = 8.0, 4.0

    # Act
    cut(game_video, tmp_path, pre=pre, post=post)

    # Assert: clips.json exists
    clips_json = tmp_path / "clips.json"
    assert clips_json.exists(), "clips.json was not written by cut()"

    data = json.loads(clips_json.read_text())

    # Top-level structure
    assert data["version"] == 1, f"expected version 1, got {data.get('version')}"
    assert "clips" in data, "clips.json missing 'clips' key"

    clips = data["clips"]

    # One entry per clip actually written (both events within range → 2 clips)
    review_clips = sorted((tmp_path / "review").glob("clip_*.mp4"))
    assert not stale.exists()
    assert len(clips) == len(review_clips), (
        f"clips.json has {len(clips)} entries but {len(review_clips)} .mp4 files in review/"
    )

    # Each entry has the required keys and correct values
    event_times = [2.0, 5.0]
    for entry, expected_t in zip(clips, event_times):
        assert "name" in entry, f"entry missing 'name': {entry}"
        assert "index" in entry, f"entry missing 'index': {entry}"
        assert "t" in entry, f"entry missing 't': {entry}"
        assert "start" in entry, f"entry missing 'start': {entry}"
        assert "pre" in entry, f"entry missing 'pre': {entry}"
        assert "post" in entry, f"entry missing 'post': {entry}"

        assert entry["t"] == expected_t, f"entry t={entry['t']!r} expected {expected_t}"
        assert entry["pre"] == pre, f"entry pre={entry['pre']!r} expected {pre}"
        assert entry["post"] == post, f"entry post={entry['post']!r} expected {post}"

        expected_start = max(0.0, expected_t - pre)
        assert entry["start"] == expected_start, (
            f"entry start={entry['start']!r}, expected max(0.0, {expected_t}-{pre})={expected_start}"
        )

        # name should match the clip filename in review/
        assert (tmp_path / "review" / entry["name"]).exists(), (
            f"clip file {entry['name']!r} referenced in clips.json does not exist"
        )
