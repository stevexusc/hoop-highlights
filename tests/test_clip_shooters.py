"""Review-time unavailable routing and player assignment behavior."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from hoopclips import annotations, pipeline
from hoopclips.events import CandidateEvent, save_events


def _review_clips(workdir: Path, count: int = 3) -> None:
    review = workdir / "review"
    review.mkdir(parents=True)
    for index in range(1, count + 1):
        (review / f"clip_{index:03d}_t{index}.0.mp4").write_bytes(b"clip")


def test_confirm_routes_unavailable_and_records_players(tmp_path) -> None:
    _review_clips(tmp_path)

    moved = pipeline.confirm(
        tmp_path,
        "1,2",
        unavailable_spec="3",
        scorer_overrides={2: "p04"},
        capture_dataset=False,
    )

    assert [path.name for path in moved] == [
        "clip_001_t1.0.mp4",
        "clip_002_t2.0.mp4",
    ]
    assert sorted(path.name for path in (tmp_path / "confirmed").iterdir()) == [
        "clip_001_t1.0.mp4",
        "clip_002_t2.0.mp4",
    ]
    assert [path.name for path in (tmp_path / "unavailable").iterdir()] == [
        "clip_003_t3.0.mp4"
    ]
    assert list((tmp_path / "review").iterdir()) == []
    assert pipeline.load_clip_shooters(tmp_path) == {2: "p04"}
    assert pipeline.resolve_clip_scorer(tmp_path, 1) == {
        "player": "p00", "label": "Primary player", "source": "default",
    }
    assert pipeline.resolve_clip_scorer(tmp_path, 2)["source"] == "human"


def test_confirm_rejects_overlap_without_moving_clips(tmp_path) -> None:
    _review_clips(tmp_path, count=2)

    with pytest.raises(pipeline.PipelineError, match="both kept and unavailable"):
        pipeline.confirm(
            tmp_path,
            "1",
            unavailable_spec="1",
            capture_dataset=False,
        )

    assert len(list((tmp_path / "review").glob("clip_*.mp4"))) == 2
    assert not (tmp_path / "confirmed").exists()
    assert not (tmp_path / "unavailable").exists()


def test_confirm_rejects_override_for_non_kept_clip_before_moving(tmp_path) -> None:
    _review_clips(tmp_path, count=2)

    with pytest.raises(pipeline.PipelineError, match="not kept"):
        pipeline.confirm(
            tmp_path,
            "1",
            scorer_overrides={2: "p03"},
            capture_dataset=False,
        )

    assert len(list((tmp_path / "review").glob("clip_*.mp4"))) == 2


def test_assemble_filters_human_player_assignments_and_defaults_to_primary(
    tmp_path, monkeypatch
) -> None:
    confirmed = tmp_path / "confirmed"
    confirmed.mkdir()
    first = confirmed / "clip_001_t1.0.mp4"
    third = confirmed / "clip_002_t2.0.mp4"
    first.write_bytes(b"one")
    third.write_bytes(b"three")
    # Clip 1 intentionally has no persisted row: it resolves to project Primary (p00).
    pipeline.save_clip_shooters(tmp_path, {2: "p03"})

    assembled: list[list[Path]] = []

    def fake_concat(clips, out, progress_cb=None):
        assembled.append(list(clips))
        out.write_bytes(b"reel")
        if progress_cb:
            progress_cb(1_000_000)

    monkeypatch.setattr(pipeline.doctor, "check_free_space", lambda *args: None)
    monkeypatch.setattr(pipeline.ffmpeg, "probe_duration", lambda clip: 1.0)
    monkeypatch.setattr(pipeline.ffmpeg, "concat_clips", fake_concat)

    pipeline.assemble(tmp_path, tmp_path / "p03.mp4", player="p03")
    pipeline.assemble(tmp_path, tmp_path / "p00.mp4", player="p00")

    assert assembled == [[third], [first]]


def test_assemble_player1_includes_reviewed_shots_and_assists(
    tmp_path, monkeypatch
) -> None:
    confirmed = tmp_path / "confirmed"
    confirmed.mkdir()
    clips = [confirmed / f"clip_{index:03d}_t{index}.0.mp4" for index in range(1, 4)]
    for clip in clips:
        clip.write_bytes(b"clip")
    annotations.update_target_highlights(
        tmp_path,
        "p01",
        shot_indices={1},
        assist_indices={2},
        none_indices={3},
    )
    assembled: list[list[Path]] = []

    def fake_concat(selected, out, progress_cb=None):
        assembled.append(list(selected))
        out.write_bytes(b"reel")

    monkeypatch.setattr(pipeline.doctor, "check_free_space", lambda *args: None)
    monkeypatch.setattr(pipeline.ffmpeg, "probe_duration", lambda clip: 1.0)
    monkeypatch.setattr(pipeline.ffmpeg, "concat_clips", fake_concat)

    pipeline.assemble(tmp_path, tmp_path / "p01.mp4", player="p01")

    assert assembled == [clips[:2]]


def test_imported_scorer_wins_default_until_human_deliberately_corrects(tmp_path) -> None:
    save_events(
        [CandidateEvent(t=1.0, player="Sam")],
        tmp_path / "candidates.json",
    )

    assert pipeline.resolve_clip_scorer(tmp_path, 1) == {
        "player": "Sam", "label": "Sam", "source": "imported",
    }

    annotations.update_scorer_overrides(tmp_path, {1: "p00"})
    assert pipeline.resolve_clip_scorer(tmp_path, 1) == {
        "player": "p00", "label": "Primary player", "source": "human",
    }


def test_primary_player_name_is_project_metadata_not_per_clip_rows(tmp_path) -> None:
    annotations.configure_primary_player(tmp_path, "Ava")

    state = annotations.load_state(tmp_path)
    assert state["primary_player"] == {"id": "p00", "name": "Ava"}
    assert state["scorer_overrides"] == {}
    assert state["target_highlights"] == {}
    assert state["target_presence"] == {}
    assert state["spotlights"] == {}
    assert pipeline.resolve_clip_scorer(tmp_path, 99) == {
        "player": "p00", "label": "Ava", "source": "default",
    }


def test_target_presence_is_independent_from_scorer_attribution(tmp_path) -> None:
    annotations.update_target_presence(
        tmp_path,
        "p01",
        present_indices={1, 13, 17},
        absent_indices=set(range(1, 20)) - {1, 13, 17},
    )

    state = annotations.load_state(tmp_path)
    assert state["target_presence"]["13"] == {
        "player": "p01",
        "label": "Player 1",
        "present": True,
        "source": "assisted",
    }
    assert state["target_presence"]["2"]["present"] is False
    assert annotations.resolve_scorer(state, 13) == {
        "player": "p00", "label": "Primary player", "source": "default",
    }


def test_target_presence_rejects_conflicting_review(tmp_path) -> None:
    with pytest.raises(annotations.AnnotationError, match="both present and absent"):
        annotations.update_target_presence(
            tmp_path,
            "p01",
            present_indices={3},
            absent_indices={3},
        )


def test_target_highlights_distinguish_shot_assist_and_none(tmp_path) -> None:
    annotations.update_target_highlights(
        tmp_path,
        "p01",
        shot_indices={2},
        assist_indices={4},
        none_indices={1, 3},
    )

    highlights = annotations.load_state(tmp_path)["target_highlights"]
    assert highlights["2"] == {
        "player": "p01", "label": "Player 1", "role": "shot", "source": "human",
    }
    assert highlights["4"]["role"] == "assist"
    assert highlights["1"]["role"] == "none"


def test_target_highlights_reject_conflicting_roles(tmp_path) -> None:
    with pytest.raises(annotations.AnnotationError, match="both shot and assist"):
        annotations.update_target_highlights(
            tmp_path,
            "p01",
            shot_indices={3},
            assist_indices={3},
        )


def test_legacy_clip_shooters_rows_migrate_as_human_overrides(tmp_path) -> None:
    (tmp_path / "clip_shooters.json").write_text(json.dumps({
        "version": 1,
        "default": "p01",
        "clips": {"1": "p04"},
    }))

    assert pipeline.load_clip_shooters(tmp_path) == {1: "p04"}
    assert pipeline.resolve_clip_scorer(tmp_path, 1)["source"] == "human"
    # The old implicit p01 default is not imported as truth for missing rows.
    assert pipeline.resolve_clip_scorer(tmp_path, 2)["player"] == "p00"
