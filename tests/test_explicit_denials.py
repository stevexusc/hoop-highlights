"""Review/export regressions: uncertainty and lack of review are never negatives."""
import json

import pytest

from hoopclips import annotations, dataset, pipeline
from hoopclips.events import CandidateEvent, save_events


def prepare(workdir):
    (workdir / "review").mkdir(parents=True)
    events = [CandidateEvent(i, source="rim", verification_status="uncertain",
                             proposal_id=f"event-{i}") for i in range(1, 4)]
    save_events(events, workdir / "candidates.json")
    clips = []
    for i, event in enumerate(events, 1):
        name = f"clip_{i:03d}_t{i}.0.mp4"
        (workdir / "review" / name).write_bytes(b"placeholder")
        clips.append({"index": i, "name": name, "t": i, "start": 0,
                      "proposal_id": event.proposal_id})
    (workdir / "clips.json").write_text(json.dumps({"clips": clips}))


def rows(root):
    return [json.loads(line) for line in (root / "manifest.jsonl").read_text().splitlines()]


def test_partial_confirm_never_exports_unreviewed_uncertain_clips(tmp_path, monkeypatch):
    prepare(tmp_path)
    monkeypatch.setattr("hoopclips.ffmpeg.save_frame", lambda *args: None)
    root = tmp_path / "dataset"
    pipeline.confirm(tmp_path, "1", dataset_root=root)
    assert [(r["event_index"], r["label"]) for r in rows(root)] == [(1, "make")]
    pipeline.confirm(tmp_path, "", deny_spec="2", dataset_root=root)
    assert [(r["event_index"], r["label"]) for r in rows(root)] == [(1, "make"), (2, "non_make")]
    assert annotations.load_state(tmp_path)["shot_reviews"]["2"]["source"] == "human"
    pipeline.confirm(tmp_path, "", unavailable_spec="2", dataset_root=root)
    assert [(r["event_index"], r["label"]) for r in rows(root)] == [(1, "make")]
    assert annotations.load_state(tmp_path)["shot_reviews"] == {}


def test_correcting_denial_to_keep_replaces_negative(tmp_path, monkeypatch):
    prepare(tmp_path)
    monkeypatch.setattr("hoopclips.ffmpeg.save_frame", lambda *args: None)
    root = tmp_path / "dataset"
    pipeline.confirm(tmp_path, "", deny_spec="1", dataset_root=root)
    pipeline.confirm(tmp_path, "1", dataset_root=root)
    assert [r["label"] for r in rows(root)] == ["make"]
    assert annotations.load_state(tmp_path)["shot_reviews"] == {}


@pytest.mark.parametrize("keep,denied,unavailable", [("1", "1", ""), ("", "1", "1"), ("1", "99", "")])
def test_invalid_denials_fail_before_mutating_reviews(tmp_path, keep, denied, unavailable):
    prepare(tmp_path)
    with pytest.raises(pipeline.PipelineError):
        pipeline.confirm(tmp_path, keep, deny_spec=denied, unavailable_spec=unavailable)
    assert len(list((tmp_path / "review").glob("*.mp4"))) == 3
    assert not (tmp_path / "confirmed").exists()


def test_recut_remaps_explicit_denials_by_identity(tmp_path, game_video):
    save_events([CandidateEvent(5, proposal_id="same")], tmp_path / "candidates.json")
    pipeline.cut(game_video, tmp_path, pre=1, post=1)
    pipeline.confirm(tmp_path, "", deny_spec="1", capture_dataset=False)
    save_events([CandidateEvent(2, proposal_id="new"), CandidateEvent(5, proposal_id="same")],
                tmp_path / "candidates.json")
    pipeline.cut(game_video, tmp_path, pre=1, post=1)
    assert annotations.load_state(tmp_path)["shot_reviews"] == {
        "2": {"decision": "deny", "source": "human"},
    }


def test_capture_removes_legacy_inferred_negatives_but_preserves_other_games(tmp_path, monkeypatch):
    prepare(tmp_path)
    monkeypatch.setattr("hoopclips.ffmpeg.save_frame", lambda *args: None)
    root = tmp_path / "dataset"
    root.mkdir()
    stale = {"game_id": tmp_path.name, "event_index": 2, "label": "non_make"}
    other = {"game_id": "another-game", "event_index": 2, "label": "non_make"}
    (root / "manifest.jsonl").write_text(json.dumps(stale) + "\n" + json.dumps(other) + "\n")
    dataset.capture(tmp_path, dataset_root=root)
    assert rows(root) == [other]
