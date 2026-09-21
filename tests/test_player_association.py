"""Unit tests for clip→player association: multi-color presence scoring, manual-label
attribution, and the --player resolver. These stub ffmpeg so they stay fast and
ML/video-free; the end-to-end behaviour is covered by features/per_player_reel.feature."""
from __future__ import annotations

from pathlib import Path

import pytest

from hoopclips import players
from hoopclips.events import CandidateEvent


# ---------------------------------------------------------------------------
# Manual detector — exact player attribution from the input
# ---------------------------------------------------------------------------

def test_manual_csv_reads_player_column(tmp_path: Path) -> None:
    """A 3rd CSV column is carried onto CandidateEvent.player verbatim (exact source)."""
    from hoopclips.detectors.manual import ManualDetector

    csv = tmp_path / "makes.csv"
    csv.write_text("time,note,player\n4.0,layup,jersey-23\n16.0,three,\n")
    events = ManualDetector().detect(tmp_path / "game.mp4", timestamps=csv)

    assert [e.player for e in events] == ["jersey-23", ""]
    assert events[0].note == "layup"


def test_manual_json_reads_player_field(tmp_path: Path) -> None:
    """JSON events carry an optional `player` field through to the event."""
    from hoopclips.detectors.manual import ManualDetector

    js = tmp_path / "makes.json"
    js.write_text('{"events": [{"t": 4.0, "player": "Sam"}, {"t": 16.0}]}')
    events = ManualDetector().detect(tmp_path / "game.mp4", timestamps=js)

    assert [e.player for e in events] == ["Sam", ""]


def test_candidate_event_player_defaults_empty() -> None:
    """player is backward-compatible: old call sites with no player still construct."""
    assert CandidateEvent(t=1.0).player == ""


# ---------------------------------------------------------------------------
# associate_events — every roster color scored, presence threshold applied
# ---------------------------------------------------------------------------

def _stub_shares(monkeypatch, mapping: dict[float, dict[str, int]], duration: float = 30.0) -> None:
    """Stub ffmpeg so _diff_colors returns canned counts per event time.

    `mapping` maps an event `t` to {color: moving-pixel-count}. _frame_pair returns the
    event `t` so the offset frames around it all resolve to the same canned counts.
    """
    monkeypatch.setattr(players.ffmpeg, "probe_duration", lambda video: duration)

    def fake_frame_pair(video, t, dur):
        # round back to the nearest base event time (offsets are -1/0/+1)
        base = min(mapping, key=lambda b: abs(b - t))
        return ("A", base, 0.0)  # carry the base time through to fake_diff

    def fake_diff(frame_a, frame_b):
        base = frame_b
        return (dict(mapping[base]), {}, {})

    monkeypatch.setattr(players, "_frame_pair", fake_frame_pair)
    monkeypatch.setattr(players, "_diff_colors", fake_diff)


def test_associate_scores_all_colors_and_thresholds(monkeypatch) -> None:
    """Clip 1: red 60% / blue 40% → both present. Clip 2: blue 95% → only blue present."""
    roster = [{"id": "c01", "color": "red"}, {"id": "c02", "color": "blue"}]
    events = [CandidateEvent(t=4.0), CandidateEvent(t=16.0)]
    _stub_shares(monkeypatch, {4.0: {"red": 60, "blue": 40}, 16.0: {"red": 5, "blue": 95}})

    clips = players.associate_events(Path("game.mp4"), events, roster)

    assert clips[0]["color_shares"] == {"red": 0.6, "blue": 0.4}
    assert set(clips[0]["players"]) == {"c01", "c02"}
    assert clips[1]["color_shares"] == {"red": 0.05, "blue": 0.95}
    assert clips[1]["players"] == ["c02"]  # red 5% is below PRESENCE_SHARE


def test_associate_records_exact_attribution(monkeypatch) -> None:
    """An event carrying a player label records it as attributed_player (exact source)."""
    roster = [{"id": "c01", "color": "red"}]
    events = [CandidateEvent(t=4.0, player="jersey-23"), CandidateEvent(t=16.0)]
    _stub_shares(monkeypatch, {4.0: {"red": 100}, 16.0: {"red": 100}})

    clips = players.associate_events(Path("game.mp4"), events, roster)

    assert clips[0]["attributed_player"] == "jersey-23"
    assert clips[1]["attributed_player"] is None


def test_associate_merges_same_colored_players(monkeypatch) -> None:
    """Honesty: two same-colored roster ids both get associated (the merge is explicit)."""
    roster = [{"id": "c01", "color": "red"}, {"id": "c02", "color": "red"}]
    events = [CandidateEvent(t=4.0)]
    _stub_shares(monkeypatch, {4.0: {"red": 100}})

    clips = players.associate_events(Path("game.mp4"), events, roster)
    assert set(clips[0]["players"]) == {"c01", "c02"}


# ---------------------------------------------------------------------------
# resolve_player — id / color / name / attributed-label resolution
# ---------------------------------------------------------------------------

_ROSTER = {
    "players": [{"id": "c01", "color": "red"}, {"id": "c02", "color": "blue"}],
    "selected": "c01",
    "selected_name": "Sam",
}
_CLIP_PLAYERS = {
    "clips": [
        {"index": 1, "players": ["c01", "c02"], "attributed_player": "jersey-23"},
        {"index": 2, "players": ["c02"], "attributed_player": None},
        {"index": 3, "players": ["c01"], "attributed_player": "jersey-23"},
    ]
}


def test_resolve_by_color() -> None:
    label, indices = players.resolve_player(_ROSTER, _CLIP_PLAYERS, "blue")
    assert indices == {1, 2}


def test_resolve_by_roster_id() -> None:
    label, indices = players.resolve_player(_ROSTER, _CLIP_PLAYERS, "c01")
    assert indices == {1, 3}


def test_resolve_by_selected_name() -> None:
    label, indices = players.resolve_player(_ROSTER, _CLIP_PLAYERS, "Sam")
    assert label == "Sam"
    assert indices == {1, 3}  # name → selected hint id c01


def test_resolve_by_attributed_label() -> None:
    label, indices = players.resolve_player(_ROSTER, _CLIP_PLAYERS, "jersey-23")
    assert indices == {1, 3}


def test_resolve_unknown_raises_with_available() -> None:
    with pytest.raises(players.PlayersError) as exc:
        players.resolve_player(_ROSTER, _CLIP_PLAYERS, "p99")
    msg = str(exc.value)
    assert "available" in msg
    assert "jersey-23" in msg  # attributed labels are surfaced too
