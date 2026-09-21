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
from hoopclips.events import CandidateEvent, load_events, save_events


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


def test_assemble_uses_saved_reel_order(game_video, tmp_path, monkeypatch):
    _confirm_two_clips(game_video, tmp_path)
    pipeline.save_reel_order(tmp_path, [2, 1])
    seen: list[str] = []

    monkeypatch.setattr(ffmpeg, "probe_duration", lambda _clip: 1.0)

    def fake_concat(clips, out, progress_cb=None):
        seen.extend(clip.name for clip in clips)
        out.write_bytes(b"ordered reel")
        if progress_cb:
            progress_cb(2_000_000)

    monkeypatch.setattr(ffmpeg, "concat_clips", fake_concat)

    pipeline.assemble(tmp_path, tmp_path / "reel.mp4")

    assert seen == ["clip_002_t5.0.mp4", "clip_001_t2.0.mp4"]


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
    _assert_progress([c for c in calls if c[0] == "scan"], "scan")
    _assert_progress([c for c in calls if c[0] == "verify"], "verify")


def test_detect_video_parts_offsets_events_and_uses_each_parts_options(
    tmp_path, monkeypatch
):
    videos = [tmp_path / "one.mp4", tmp_path / "two.mp4"]
    for video in videos:
        video.write_bytes(video.name.encode())
    merged = tmp_path / "merged.mp4"
    merged.write_bytes(b"merged")
    seen: list[tuple[str, str, str]] = []

    class Detector:
        def detect(self, video, **options):
            seen.append((video.name, options["rim"], str(options["cache_dir"])))
            options["progress_cb"]("scan", 1.0)
            return [CandidateEvent(t=2.0, source="rim")]

    monkeypatch.setattr(pipeline, "get_detector", lambda _name: Detector())
    monkeypatch.setattr(pipeline.ffmpeg, "probe_duration", lambda _video: 10.0)
    progress: list[tuple[str, float]] = []

    events = pipeline.detect_video_parts(
        videos,
        "rim",
        tmp_path,
        options_by_part=[{"rim": "1,2,3,4"}, {"rim": "5,6,7,8"}],
        output_video=merged,
        progress_cb=lambda phase, fraction: progress.append((phase, fraction)),
        verify=False,
    )

    assert [event.t for event in events] == [2.0, 12.0]
    assert [row[:2] for row in seen] == [
        ("one.mp4", "1,2,3,4"),
        ("two.mp4", "5,6,7,8"),
    ]
    assert seen[0][2] != seen[1][2]
    assert ("scan", 0.5) in progress and ("scan", 1.0) in progress
    assert [event.t for event in load_events(tmp_path / "candidates.json")] == [2.0, 12.0]
    manifest = json.loads((tmp_path / "source_parts.json").read_text())
    assert manifest["parts"] == [
        {"index": 0, "name": "one.mp4", "offset": 0.0, "duration": 10.0,
         "rim": "1,2,3,4", "rims": ["1,2,3,4"]},
        {"index": 1, "name": "two.mp4", "offset": 10.0, "duration": 10.0,
         "rim": "5,6,7,8", "rims": ["5,6,7,8"]},
    ]


def test_detect_video_parts_scans_both_hoops_and_deduplicates(tmp_path, monkeypatch):
    video = tmp_path / "game.mp4"
    merged = tmp_path / "merged.mp4"
    video.write_bytes(b"video")
    merged.write_bytes(b"merged")

    class Detector:
        def detect(self, _video, **options):
            if options["rim"] == "left":
                return [CandidateEvent(t=5.0, confidence=0.7, source="rim")]
            return [
                CandidateEvent(t=5.2, confidence=0.9, source="rim"),
                CandidateEvent(t=20.0, confidence=0.8, source="rim"),
            ]

    monkeypatch.setattr(pipeline, "get_detector", lambda _name: Detector())
    monkeypatch.setattr(pipeline.ffmpeg, "probe_duration", lambda _video: 30.0)

    events = pipeline.detect_video_parts(
        [video], "rim", tmp_path,
        options_by_part=[{"rims": ["left", "right"]}],
        output_video=merged,
    )

    assert [(event.t, event.confidence) for event in events] == [(5.2, 0.9), (20.0, 0.8)]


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
