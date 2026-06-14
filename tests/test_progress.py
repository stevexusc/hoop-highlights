"""Optional progress_cb on the slow pipeline ops (Task 1 of the progress plan).

Progress is OBSERVATIONAL ONLY: each slow op may emit progress_cb(phase, fraction)
with fraction monotonically non-decreasing in [0, 1] ending ≈1.0, but emitting it must
never change the op's output. These tests pin both the progress contract and that
observational-safety property on the real synthetic fixtures.
"""
from __future__ import annotations

import json

import pytest

from hoopclips import ffmpeg, pipeline
from hoopclips.detectors.rim import RimDetector
from hoopclips.events import CandidateEvent, save_events


def _assert_progress(calls: list[tuple[str, float]], phase: str) -> None:
    """Shared contract: called ≥1×, every fraction in [0,1], non-decreasing within the
    phase, ends ≈1.0, and every emitted label is `phase`."""
    assert calls, "progress_cb was never called"
    phase_calls = [(p, f) for p, f in calls if p == phase]
    assert phase_calls, f"no progress calls for phase {phase!r}; saw {calls}"
    fractions = [f for _, f in phase_calls]
    for f in fractions:
        assert 0.0 <= f <= 1.0, f"fraction {f} out of [0,1] for phase {phase!r}"
    for prev, nxt in zip(fractions, fractions[1:]):
        assert nxt >= prev, f"fractions not non-decreasing in {phase!r}: {fractions}"
    assert fractions[-1] >= 0.99, f"final fraction {fractions[-1]} not ≈1.0 for {phase!r}"
    # every call recorded must carry this op's phase label
    assert all(p == phase for p, _ in calls), f"unexpected phase labels in {calls}"


# --- cut -----------------------------------------------------------------------

def test_cut_reports_progress(game_video, tmp_path):
    events = [CandidateEvent(t=2.0, source="stub"), CandidateEvent(t=5.0, source="stub")]
    save_events(events, tmp_path / "candidates.json")
    calls: list[tuple[str, float]] = []
    pipeline.cut(game_video, tmp_path, pre=8.0, post=4.0,
                 progress_cb=lambda p, f: calls.append((p, f)))
    _assert_progress(calls, "cut")


def test_cut_without_cb_does_not_error(game_video, tmp_path):
    events = [CandidateEvent(t=2.0, source="stub"), CandidateEvent(t=5.0, source="stub")]
    save_events(events, tmp_path / "candidates.json")
    clips = pipeline.cut(game_video, tmp_path, pre=8.0, post=4.0)  # no cb
    assert clips


# --- assemble ------------------------------------------------------------------

def _confirm_two_clips(game_video, tmp_path):
    """Run detect→cut→confirm-all so there are confirmed clips for assemble."""
    events = [CandidateEvent(t=2.0, source="stub"), CandidateEvent(t=5.0, source="stub")]
    save_events(events, tmp_path / "candidates.json")
    pipeline.cut(game_video, tmp_path, pre=2.0, post=1.0)
    pipeline.confirm(tmp_path, "all", capture_dataset=False)


def test_assemble_reports_progress(game_video, tmp_path):
    _confirm_two_clips(game_video, tmp_path)
    calls: list[tuple[str, float]] = []
    pipeline.assemble(tmp_path, tmp_path / "reel.mp4",
                      progress_cb=lambda p, f: calls.append((p, f)))
    _assert_progress(calls, "assemble")


def test_assemble_without_cb_does_not_error(game_video, tmp_path):
    _confirm_two_clips(game_video, tmp_path)
    out = pipeline.assemble(tmp_path, tmp_path / "reel.mp4")  # no cb
    assert out.exists()


# --- rim scan_timeline / detect ------------------------------------------------

def test_rim_scan_timeline_reports_progress(rim_make_video, rim_fixture_spec, tmp_path):
    from hoopclips.detectors.rim import parse_rim_spec

    detector = RimDetector()
    box = parse_rim_spec(rim_fixture_spec)
    binary = ffmpeg.ffmpeg_path()
    duration = ffmpeg.probe_duration(rim_make_video)
    calls: list[tuple[str, float]] = []
    detector.scan_timeline(
        binary, rim_make_video, box, duration,
        progress_cb=lambda p, f: calls.append((p, f)),
    )
    _assert_progress(calls, "scan")


def test_rim_detect_reports_scan_progress(rim_make_video, rim_fixture_spec):
    calls: list[tuple[str, float]] = []
    RimDetector().detect(
        rim_make_video, rim=rim_fixture_spec, verify=False,
        progress_cb=lambda p, f: calls.append((p, f)),
    )
    _assert_progress(calls, "scan")


def test_rim_scan_timeline_without_cb_does_not_error(rim_make_video, rim_fixture_spec):
    from hoopclips.detectors.rim import parse_rim_spec

    detector = RimDetector()
    box = parse_rim_spec(rim_fixture_spec)
    binary = ffmpeg.ffmpeg_path()
    duration = ffmpeg.probe_duration(rim_make_video)
    samples = detector.scan_timeline(binary, rim_make_video, box, duration)  # no cb
    assert samples


# --- detect (manual path emits a single detect=1.0) ----------------------------

def test_detect_manual_reports_progress(game_video, tmp_path):
    makes = tmp_path / "makes.csv"
    makes.write_text("time,note\n2.0,layup\n5.0,three\n")
    calls: list[tuple[str, float]] = []
    pipeline.detect(game_video, "manual", tmp_path, timestamps=makes,
                    progress_cb=lambda p, f: calls.append((p, f)))
    _assert_progress(calls, "detect")


# --- players_scan --------------------------------------------------------------

def test_players_scan_reports_progress(players_video, tmp_path):
    calls: list[tuple[str, float]] = []
    pipeline.players_scan(players_video, tmp_path,
                          progress_cb=lambda p, f: calls.append((p, f)))
    _assert_progress(calls, "players")


def test_players_scan_without_cb_does_not_error(players_video, tmp_path):
    roster = pipeline.players_scan(players_video, tmp_path)  # no cb
    assert roster["players"]


# --- observational safety: progress must NOT change output ---------------------

def test_cut_output_identical_with_and_without_cb(game_video, tmp_path):
    events = [CandidateEvent(t=2.0, source="stub"), CandidateEvent(t=5.0, source="stub")]

    with_dir = tmp_path / "with_cb"
    without_dir = tmp_path / "without_cb"
    with_dir.mkdir()
    without_dir.mkdir()
    save_events(events, with_dir / "candidates.json")
    save_events(events, without_dir / "candidates.json")

    clips_with = pipeline.cut(game_video, with_dir, pre=2.0, post=1.0,
                              progress_cb=lambda p, f: None)
    clips_without = pipeline.cut(game_video, without_dir, pre=2.0, post=1.0)

    assert [c.name for c in clips_with] == [c.name for c in clips_without]
    meta_with = json.loads((with_dir / "clips.json").read_text())["clips"]
    meta_without = json.loads((without_dir / "clips.json").read_text())["clips"]
    assert meta_with == meta_without


def test_rim_detect_events_identical_with_and_without_cb(rim_make_video, rim_fixture_spec):
    common = dict(rim=rim_fixture_spec, verify=False)
    events_with = RimDetector().detect(rim_make_video, progress_cb=lambda p, f: None, **common)
    events_without = RimDetector().detect(rim_make_video, **common)

    assert len(events_with) == len(events_without)
    assert [round(e.t, 3) for e in events_with] == [round(e.t, 3) for e in events_without]
    assert [e.note for e in events_with] == [e.note for e in events_without]
