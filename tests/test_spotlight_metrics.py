from __future__ import annotations

from hoopclips.spotlight_metrics import score_predictions, validate_fixture


def _clip(index: int, *, marker=(100.0, 80.0), same_identity=True, **values):
    record = {
        "clip_id": f"clip-{index}",
        "status": "complete",
        "frames": [{
            "target_visible": True,
            "target_center": [100.0, 80.0],
            "target_height": 100.0,
            "marker_center": list(marker),
            "same_identity": same_identity,
        }],
        "identity_switch": False,
        "wrong_person_spans": [],
        "corrections": 0,
        "processing_s": 1.0,
        "clean_install": True,
    }
    record.update(values)
    return record


def test_perfect_arm_passes_precommitted_gate() -> None:
    metrics = score_predictions([_clip(index) for index in range(50)])

    assert metrics["marker_success_rate"] == 1.0
    assert metrics["corrections_per_10_clips"] == 0.0
    assert metrics["passes_selection_gate"] is True


def test_identity_and_wrong_person_failures_are_not_hidden_by_nearby_marker() -> None:
    clips = [_clip(index) for index in range(50)]
    clips[0] = _clip(
        0,
        same_identity=False,
        wrong_person_spans=[{"start_s": 1.0, "end_s": 1.6}],
    )

    metrics = score_predictions(clips)

    assert metrics["identity_switch_clips"] == 1
    assert metrics["catastrophic_exports"] == 1
    assert metrics["marker_success_rate"] == 0.98
    assert metrics["passes_selection_gate"] is False


def test_draft_fixture_reports_exact_blockers() -> None:
    errors = validate_fixture({
        "schema_version": 1,
        "status": "draft",
        "target_clip_count": 50,
        "clips": [],
    }, require_frozen=True)

    assert "fixture has 0/50 clips" in errors
    assert "fixture has 0/2 games" in errors
    assert "fixture status is not frozen" in errors
