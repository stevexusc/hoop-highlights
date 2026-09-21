"""Local-footage regression checks for user-reviewed plays (skipped when private video is absent)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from hoopclips import ffmpeg
from hoopclips.detectors.passthrough import filter_candidates
from hoopclips.detectors.rim import RimDetector
from hoopclips.events import CandidateEvent


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "benchmarks" / "known_plays.json"
VIDEO = (
    ROOT
    / "out-20260802-player15"
    / "video_5_DJI_20260809155314_0010_D.MP4"
)


def test_user_reviewed_0010_plays_survive_pass_through_filter() -> None:
    if not VIDEO.is_file():
        pytest.skip("private DJI_20260809155314_0010_D footage is not present")
    fixture = json.loads(FIXTURE.read_text())
    events = [
        CandidateEvent(t=float(play["rim_event_seconds"]), source="rim")
        for play in fixture["plays"]
        if play["made_basket"]
    ]

    kept = filter_candidates(
        VIDEO,
        events,
        tuple(fixture["rim_box"]),
        ffmpeg.probe_duration(VIDEO),
        ffmpeg.probe_dimensions(VIDEO),
    )

    assert [event.t for event in kept] == [event.t for event in events]


@pytest.mark.parametrize("part_index,local_mark,hoop", [
    (1, 360.173333, 0), (2, 283.382666, 1), (2, 615.082666, 1),
    (2, 936.982666, 1), (4, 995.913549, 0), (7, 88.694882, 1),
    (5, 214.1, 1), (5, 345.6, 1), (5, 554.4, 1), (5, 679.2, 1),
])
def test_fresh_discovery_recovers_reviewed_shots(part_index, local_mark, hoop, tmp_path):
    """Marks select test windows only; the detector must independently propose each shot.

    Geometry was measured on 5%, 50%, 95% source frames, not selected ball frames.
    These are local regression cases, not a held-out precision benchmark.
    """
    source = ROOT / "out-20260802-player15"
    manifest = source / "source_parts.json"
    if not manifest.exists():
        pytest.skip("private game is absent")
    part = json.loads(manifest.read_text())["parts"][part_index]
    video = source / part["name"]
    if not video.is_file():
        pytest.skip("private footage is absent")
    calibration = json.loads((ROOT / "benchmarks/shot_geometry_20260809.json").read_text())
    config = calibration[str(part_index)][hoop]
    events = RimDetector().detect(video, rim=tuple(config["box"]), opening=config["opening"],
                                  start=max(0, local_mark-10), end=local_mark+10,
                                  verify=False, cache_dir=tmp_path / "cache")
    assert any(abs(e.anchor_t-local_mark) <= 1 for e in events), [
        (e.t, e.crossing_t, e.verification_status) for e in events
    ]
