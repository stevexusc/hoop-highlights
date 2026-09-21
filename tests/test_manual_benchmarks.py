from __future__ import annotations

import json

from hoopclips.events import CandidateEvent
from hoopclips import manual_benchmarks


def test_manual_tags_become_a_persisted_auto_detector_benchmark(tmp_path):
    video = tmp_path / "game.mp4"
    video.write_bytes(b"game footage")
    truth = [
        CandidateEvent(t=10.0, source="manual", note="make"),
        CandidateEvent(t=20.0, source="manual", note="make"),
    ]

    assert manual_benchmarks.record_manual_tags(tmp_path, [video], truth, label_scope="all_baskets") == 2
    report = manual_benchmarks.score_auto_labels(
        tmp_path,
        [video],
        [
            CandidateEvent(t=9.8, source="rim"),
            CandidateEvent(t=41.0, source="rim"),
        ],
    )

    assert report is not None
    assert report["matched_count"] == 1
    assert report["precision"] == 0.5
    assert report["recall"] == 0.5
    assert report["f1"] == 0.5
    assert report["missed_truth"] == [20.0]
    saved = json.loads((tmp_path / manual_benchmarks.REPORT_FILENAME).read_text())
    assert saved == report


def test_manual_benchmark_only_matches_the_same_video_parts(tmp_path):
    first = tmp_path / "first.mp4"
    other = tmp_path / "other.mp4"
    first.write_bytes(b"first game")
    other.write_bytes(b"different game")
    manual_benchmarks.record_manual_tags(
        tmp_path, [first], [CandidateEvent(t=10.0, source="manual")]
    )

    assert manual_benchmarks.score_auto_labels(
        tmp_path, [other], [CandidateEvent(t=10.0, source="rim")]
    ) is None


def test_false_positives_use_same_scoped_matching_as_precision(tmp_path):
    video = tmp_path / "game.mp4"
    video.write_bytes(b"game footage")
    # The global match is valid, but its truth lies outside the exhaustive range.
    manual_benchmarks.record_manual_tags(
        tmp_path, [video], [CandidateEvent(9.8)], exhaustive_ranges=[[10, 20]]
    )
    report = manual_benchmarks.score_auto_labels(tmp_path, [video], [CandidateEvent(10.2)])
    assert report["matched_count"] == 1
    assert report["precision"] == 0.0
    assert report["false_positive_detections"] == [10.2]
    assert report["unmatched_detections"] == []
