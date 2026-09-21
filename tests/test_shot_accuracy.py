"""Timing/uncertainty regressions, including real ffmpeg extraction and cutting."""
from dataclasses import replace
import json

import pytest

from hoopclips import ffmpeg, manual_benchmarks, pipeline
from hoopclips import annotations
from hoopclips.detectors import passthrough
from hoopclips.detectors.rim import RimDetector, parse_rim_spec
from hoopclips.events import CandidateEvent, load_events, save_events


def test_delayed_crossing_is_refined_without_moving_original_trigger(rim_make_video, rim_fixture_spec):
    # Real synthetic ball crosses near 6.3s; the old 3.0..4.5s verification cannot see it.
    event = CandidateEvent(t=3.4, source="rim", proposal_id="stable")
    diagnostics = []
    kept = passthrough.filter_candidates(
        rim_make_video, [event], parse_rim_spec(rim_fixture_spec),
        ffmpeg.probe_duration(rim_make_video), ffmpeg.probe_dimensions(rim_make_video),
        diagnostics_cb=diagnostics.append,
    )
    assert len(kept) == 1
    result = kept[0]
    assert result.t == 3.4 and result.proposal_id == "stable"
    assert result.verification_status == "verified_make"
    # Generated y=(t-5.5)*120, ball centre offset ~5.5; plane source y=106.
    assert result.crossing_t == pytest.approx(5.5 + (106 - 5.5) / 120, abs=0.15)
    assert len(diagnostics[0]["attempts"]) == 2
    assert diagnostics[0]["reason"] == "verified_crossing"


@pytest.mark.parametrize("source_start,sparse", [(0.0, False), (5.8, False), (0.0, True)])
def test_variable_frame_rate_and_near_start_crossings_keep_real_time(
    rim_make_video, rim_fixture_spec, tmp_path, source_start, sparse,
):
    import subprocess
    video = tmp_path / "variable-rate.mp4"
    # Keep original timestamps while varying frame spacing, rather than speeding up
    # the ball. The second case puts the crossing close to a newly cut file's start.
    selection = ("if(lt(t,1),not(mod(n,2)),not(mod(n,3)))" if sparse
                 else "not(eq(mod(n,7),1))")
    subprocess.run([
        ffmpeg.ffmpeg_path(), "-ss", str(source_start), "-i", str(rim_make_video),
        "-vf", f"select='{selection}'",
        "-fps_mode", "vfr", "-c:v", "libx264", "-preset", "ultrafast",
        "-loglevel", "error", "-y", str(video),
    ], check=True)
    expected = 5.5 + (106 - 5.5) / 120 - source_start
    result = passthrough.filter_candidates(
        video, [CandidateEvent(max(0.1, 3.4-source_start), source="rim")],
        parse_rim_spec(rim_fixture_spec), ffmpeg.probe_duration(video),
        ffmpeg.probe_dimensions(video),
    )[0]
    if sparse:
        # At ~3.3 fps the short crossing has insufficient evidence. Resampling cannot
        # manufacture the missing observations: retain it without inventing a crossing.
        assert result.verification_status == "uncertain"
        assert result.crossing_t is None
    else:
        assert result.verification_status == "verified_make"
        assert result.crossing_t == pytest.approx(expected, abs=0.2)


def test_no_ball_is_uncertain_not_a_verified_miss(rim_miss_video, rim_fixture_spec):
    records = []
    result = passthrough.filter_candidates(
        rim_miss_video, [CandidateEvent(t=6, source="rim")], parse_rim_spec(rim_fixture_spec),
        20, (320, 240), diagnostics_cb=records.append,
    )[0]
    assert result.verification_status == "uncertain"
    assert result.crossing_t is None and result.anchor_t == 6
    assert records[0]["included"] is True
    # The fixture has a roaming ball below the hoop; it never crosses the gate.
    assert records[0]["reason"] == "no_crossing_observed"


def test_competing_crossings_are_uncertain(monkeypatch, tmp_path):
    monkeypatch.setattr(passthrough, "_frames_for_event", lambda *a, **kw: (50, 60, [b"frame"]))
    crossings = [passthrough.BallTrajectory(4, 20, 0.9, frame) for frame in (3, 15)]
    monkeypatch.setattr(passthrough, "crossing_evidence", lambda *a, **kw: (crossings, 2))
    records = []
    result = passthrough.filter_candidates(tmp_path / "v.mp4", [CandidateEvent(5, source="rim")],
                                         (10, 10, 30, 20), 20, (100, 100),
                                         diagnostics_cb=records.append)[0]
    assert result.crossing_t is None
    assert records[0]["reason"] == "competing_crossings"


def test_extraction_failure_is_diagnosed_and_kept_even_in_verified_only_mode(monkeypatch, tmp_path):
    def fail(*args, **kwargs):
        raise ffmpeg.FFmpegError("decoder failed")
    monkeypatch.setattr(passthrough, "_frames_for_event", fail)
    records = []
    result = passthrough.filter_candidates(tmp_path / "v.mp4", [CandidateEvent(5, source="rim")],
                                         (10, 10, 30, 20), 20, (100, 100),
                                         keep_uncertain=False, diagnostics_cb=records.append)[0]
    assert result.verification_status == "uncertain"
    assert records[0]["attempts"][0]["error"] == "decoder failed"


def test_refined_clip_contains_crossing_and_post_roll(game_video, tmp_path):
    event = CandidateEvent(2, source="rim", crossing_t=5, verification_status="verified_make")
    save_events([event], tmp_path / "candidates.json")
    files = pipeline.cut(game_video, tmp_path, pre=2, post=2)
    clip = json.loads((tmp_path / "clips.json").read_text())["clips"][0]
    assert (clip["t"], clip["anchor_t"], clip["start"], clip["end"]) == (2, 5, 3, 7)
    assert ffmpeg.probe_duration(files[0]) == pytest.approx(4, abs=0.15)
    assert "t2.0" in files[0].name  # filename remains an original-event reference


def test_source_boundary_does_not_include_unrelated_next_part(game_video, tmp_path):
    event = CandidateEvent(5, source="rim", crossing_t=6, verification_status="verified_make",
                           part_start=4, part_end=7, source_part=1)
    save_events([event], tmp_path / "candidates.json")
    pipeline.cut(game_video, tmp_path)
    clip = json.loads((tmp_path / "clips.json").read_text())["clips"][0]
    assert (clip["start"], clip["end"], clip["boundary_truncated"]) == (4, 7, True)


def test_legacy_manual_and_refined_event_round_trip(tmp_path):
    path = tmp_path / "events.json"
    path.write_text('{"events":[{"t":5,"source":"manual","player":"jersey-15"}]}')
    manual = load_events(path)[0]
    assert replace(manual, crossing_t=8, verification_status="verified_make").anchor_t == 5
    refined = CandidateEvent(5, source="rim", crossing_t=7, verification_status="verified_make",
                             part_start=0, part_end=10, source_part=2, hoop_id=1, proposal_id="stable")
    moved = refined.offset(20)
    assert (moved.t, moved.crossing_t, moved.part_start, moved.part_end) == (25, 27, 20, 30)
    assert moved.proposal_id == "stable"
    save_events([manual, moved], path)
    assert load_events(path) == [manual, moved]


def test_matching_maximizes_cardinality_before_timing_error():
    # Greedy picks .6 for 0, stranding 1.4; the optimal match uses -.9 and .6.
    truth, predicted = [0, 1.4], [-0.9, 0.6]
    assert manual_benchmarks.match_times(truth, predicted, 1) == [(0, 0), (1, 1)]
    assert len(manual_benchmarks.match_times(truth[::-1], predicted, 1)) == 2
    assert manual_benchmarks.match_times([1], [0.1, 1.2], 1) == [(0, 1)]


def test_incomplete_truth_reports_recall_without_false_precision(tmp_path):
    video = tmp_path / "game.mp4"
    video.write_bytes(b"video")
    manual_benchmarks.record_manual_tags(tmp_path, [video], [CandidateEvent(10)])
    events = [CandidateEvent(7, source="rim", crossing_t=10, verification_status="verified_make"),
              CandidateEvent(30, source="rim", verification_status="uncertain")]
    report = manual_benchmarks.score_auto_labels(tmp_path, [video], events)
    assert report["recall"] == 1
    assert report["precision"] is None and report["f1"] is None
    assert report["false_positive_detections"] == []
    assert report["unmatched_detections"] == [30]
    assert report["trigger_matched_count"] == 0
    assert report["verified_matched_count"] == 1


def test_precision_only_counts_exhaustive_windows(tmp_path):
    video = tmp_path / "game.mp4"
    video.write_bytes(b"video")
    manual_benchmarks.record_manual_tags(tmp_path, [video], [CandidateEvent(10)],
                                         exhaustive_ranges=[[0, 20]])
    report = manual_benchmarks.score_auto_labels(tmp_path, [video],
                                                 [CandidateEvent(10), CandidateEvent(15), CandidateEvent(40)])
    assert report["precision"] == 0.5
    assert report["false_positive_detections"] == [15]


def test_pixel_predicate_version_invalidates_legacy_cache(tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"video")
    detector = RimDetector()
    cache, path = detector._load_cache(tmp_path, video, (1, 1, 20, 20))
    cache["segments"]["0-1"] = [[0, 100]]
    cache["video"].pop("pixel_predicate_version")
    path.write_text(json.dumps(cache))
    fresh, _ = detector._load_cache(tmp_path, video, (1, 1, 20, 20))
    assert fresh["segments"] == {}


def test_explicit_opening_must_be_inside_analysis_crop(tmp_path):
    with pytest.raises(ValueError, match="opening"):
        passthrough.filter_candidates(tmp_path / "v.mp4", [], (10, 10, 30, 20),
                                      20, (100, 100), opening=(200, 250, 20))


def test_recut_preserves_review_by_identity_when_indices_shift(game_video, tmp_path):
    old = CandidateEvent(5, source="rim", proposal_id="basket-a")
    save_events([old], tmp_path / "candidates.json")
    pipeline.cut(game_video, tmp_path, pre=1, post=1)
    pipeline.confirm(tmp_path, "1", capture_dataset=False)
    state = annotations.load_state(tmp_path)
    state["target_highlights"]["1"] = {"player": "p01", "role": "assist", "source": "human"}
    annotations.save_state(tmp_path, state)
    save_events([CandidateEvent(2, source="rim", proposal_id="new-basket"),
                 replace(old, crossing_t=6, verification_status="verified_make")],
                tmp_path / "candidates.json")
    pipeline.cut(game_video, tmp_path, pre=1, post=1)
    assert (tmp_path / "review/clip_001_t2.0.mp4").exists()
    assert (tmp_path / "confirmed/clip_002_t5.0.mp4").exists()
    state = annotations.load_state(tmp_path)
    assert "1" not in state["target_highlights"]
    assert state["target_highlights"]["2"]["role"] == "assist"
    assert list((tmp_path / "previous-review").glob("*/confirmed/clip_001_t5.0.mp4"))


def test_failed_recut_keeps_existing_review(game_video, tmp_path, monkeypatch):
    save_events([CandidateEvent(5)], tmp_path / "candidates.json")
    original = pipeline.cut(game_video, tmp_path, pre=1, post=1)[0]
    metadata = (tmp_path / "clips.json").read_bytes()
    def fail(*args, **kwargs):
        raise ffmpeg.FFmpegError("encoding failed")
    monkeypatch.setattr(ffmpeg, "cut_clip", fail)
    with pytest.raises(ffmpeg.FFmpegError):
        pipeline.cut(game_video, tmp_path)
    assert original.exists()
    assert (tmp_path / "clips.json").read_bytes() == metadata


def test_alternate_planes_on_same_track_are_one_crossing(monkeypatch):
    # A slow drop crosses tolerance planes more than four frames apart.
    track = [passthrough.BallBlob(i, 36, 30, 15+i*2, 6, 6) for i in range(20)]
    monkeypatch.setattr(passthrough, "transient_masks", lambda *a: [])
    monkeypatch.setattr(passthrough, "_tracks_from_masks", lambda *a: [track])
    crossings, _ = passthrough.crossing_evidence(60, 80, [b"dummy"], 30, 5, 50, 40)
    assert len(crossings) == 1


def test_high_rate_retry_recovers_crossing(monkeypatch, tmp_path):
    monkeypatch.setattr(passthrough, "_frames_for_event",
                        lambda *a, **kw: (50, 60, [bytes([int(kw["fps"])])]))
    def evidence(w, h, frames, *a, **kw):
        if frames[0] == bytes([30]):
            return [passthrough.BallTrajectory(4, 20, .9, 60)], 1
        return [], 0
    monkeypatch.setattr(passthrough, "crossing_evidence", evidence)
    result = passthrough.filter_candidates(tmp_path / "v.mp4", [CandidateEvent(5, source="rim")],
                                         (10, 10, 30, 20), 20, (100, 100))[0]
    assert result.crossing_t == 6  # expanded start=4, crossing frame=60 at 30fps
    assert result.verification_status == "verified_make"


def test_trajectory_decisions_resume_without_redecoding(rim_make_video, rim_fixture_spec, tmp_path, monkeypatch):
    options = dict(rim=rim_fixture_spec, verify=False, cache_dir=tmp_path / "cache")
    before = RimDetector().detect(rim_make_video, **options)
    def fail(*args, **kwargs):
        raise AssertionError("completed verification must not decode again")
    monkeypatch.setattr(passthrough, "_frames_for_event", fail)
    after = RimDetector().detect(rim_make_video, **options)
    assert after == before
    records = [json.loads(line) for line in (tmp_path / "cache/shot_detection_diagnostics.jsonl").read_text().splitlines()]
    assert sum(r.get("cache_hit", False) for r in records) == len(before)


def test_verification_cache_is_invalidated_by_options_and_proposal_context():
    from hoopclips.detectors.rim import verification_key, verification_options
    event = CandidateEvent(5, source="rim", proposal_id="stable")
    config = verification_options({})
    key = verification_key({"size": 100}, (0, 0, 50, 50), [event], config)
    assert key != verification_key({"size": 100}, (0, 0, 50, 50), [event], {**config, "expanded_post": 5})
    assert key != verification_key({"size": 100}, (0, 0, 50, 50), [event, CandidateEvent(6)], config)


def test_web_opening_geometry_stays_with_its_part_and_hoop():
    from hoopclips.webapp import server
    fields = {"opening_0": {"content": b"12,28,20"},
              "opening_alt_0": {"content": b"112,128,20"},
              "opening_1": {"content": b"212,228,20"}}
    assert server._opening_groups(fields, [["10,10,30,20", "110,10,30,20"],
                                          ["210,10,30,20"]]) == [
        [[12, 28, 20], [112, 128, 20]], [[212, 228, 20]],
    ]
    assert server._opening_groups({}, [["10,10,30,20"]]) == [[None]]


@pytest.mark.parametrize("raw", [b"nan,20,20", b"12,28", b"0,28,20", b"28,12,20"])
def test_web_rejects_invalid_physical_openings(raw):
    from hoopclips.webapp import server
    with pytest.raises(server.WebError, match="inside its hoop box"):
        server._opening_groups({"opening": {"content": raw}}, [["10,10,30,20"]])


def test_web_snapshot_exposes_clip_timing_and_uncertainty(tmp_path):
    from hoopclips.webapp import server
    review = tmp_path / "review"
    review.mkdir()
    name = "clip_001_t5.0.mp4"
    (review / name).write_bytes(b"placeholder")
    (tmp_path / "clips.json").write_text(json.dumps({"clips": [{
        "name": name, "t": 5, "anchor_t": 6, "crossing_t": 6,
        "verification_status": "verified_make", "boundary_truncated": True,
    }]}))
    clip = server.AppState(workdir=tmp_path).snapshot()["clips"][0]
    assert clip["anchor_t"] == clip["crossing_t"] == 6
    assert clip["verification_status"] == "verified_make"
    assert clip["boundary_truncated"] is True
