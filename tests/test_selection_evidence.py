from __future__ import annotations

import json

import pytest

from hoopclips import selection_evidence as evidence


def _record(**overrides):
    values = {
        "game_fingerprint": "g" * 64,
        "video_name": "game.mp4",
        "clip_index": 3,
        "clip_fingerprint": "c" * 64,
        "clip_name": "clip_003.mp4",
        "frame_time_s": 1.25,
        "action": "correction",
        "outcome": "corrected",
        "prompt": {"kind": "point", "x": 0.25, "y": 0.75},
        "proposal": {"candidate_id": "track-7", "confidence": 0.91, "margin": 0.2},
        "hard_negatives": [{"track_id": "track-7", "embedding": "private/n7.npy"}],
        "versions": {"tracker": "stub@1", "embedding": "none"},
        "consent": ["local_adaptation", "evaluation"],
    }
    values.update(overrides)
    return evidence.new_record(**values)


def test_append_keeps_correction_and_prelabel_proposal(tmp_path) -> None:
    record = _record()

    path = evidence.append_record(tmp_path, record)

    stored = json.loads(path.read_text())
    assert stored["action"] == "correction"
    assert stored["outcome"] == "corrected"
    assert stored["proposal"]["candidate_id"] == "track-7"
    assert stored["hard_negatives"][0]["track_id"] == "track-7"
    assert stored["consent"] == ["local_adaptation", "evaluation"]


def test_rejection_and_failure_are_valid_evidence() -> None:
    rejected = _record(action="rejection", outcome="rejected", prompt=None)
    failed = _record(action="failure", outcome="failed", proposal=None, prompt=None)

    assert rejected["outcome"] == "rejected"
    assert failed["outcome"] == "failed"


@pytest.mark.parametrize(
    "prompt",
    [
        {"kind": "point", "x": -0.1, "y": 0.5},
        {"kind": "box", "x": 0.8, "y": 0.2, "w": 0.3, "h": 0.2},
        {"kind": "polygon", "points": []},
    ],
)
def test_prompt_coordinates_are_normalized_and_bounded(prompt) -> None:
    with pytest.raises(evidence.EvidenceError):
        _record(prompt=prompt)


def test_consent_no_cannot_be_combined_with_training() -> None:
    with pytest.raises(evidence.EvidenceError):
        _record(consent=["no", "broader_training"])
