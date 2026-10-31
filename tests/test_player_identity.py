from __future__ import annotations

import json
from pathlib import Path

import pytest

from hoopclips import player_identity


def test_create_profile_copies_positive_and_hard_negative_samples(tmp_path: Path) -> None:
    positive = tmp_path / "player.jpg"
    negative = tmp_path / "wrong.jpg"
    positive.write_bytes(b"positive")
    negative.write_bytes(b"negative")
    profile_dir = tmp_path / "profile"

    profile = player_identity.create_profile(
        profile_dir, "  Player   1 ", [positive], hard_negatives=[negative]
    )

    assert profile["name"] == "Player 1"
    assert profile["automatic_eligible"] is False
    assert (profile_dir / profile["references"][0]).read_bytes() == b"positive"
    assert (profile_dir / profile["hard_negatives"][0]).read_bytes() == b"negative"
    assert player_identity.load_profile(profile_dir) == profile


def test_profile_requires_an_approved_crop(tmp_path: Path) -> None:
    with pytest.raises(player_identity.PlayerIdentityError, match="approved player crop"):
        player_identity.create_profile(tmp_path / "profile", "Player 1", [])


def _match(
    distance: float, positive: float = 0.2, confidence: float = 0.8, x: int = 1
) -> dict:
    return {
        "distance": distance,
        "positiveDistance": positive,
        "box": {"x": x, "y": 2, "w": 30, "h": 60, "confidence": confidence},
    }


def test_assess_requires_both_good_appearance_and_separation() -> None:
    assert player_identity.assess([_match(0.1), _match(0.2, x=100)])["verdict"] == "confident"
    assert player_identity.assess([_match(0.1), _match(0.11, x=100)])["verdict"] == "needs_review"
    assert (
        player_identity.assess([_match(0.1, positive=0.5), _match(0.2, x=100)])["verdict"]
        == "needs_review"
    )


def test_suggest_for_clips_writes_reviewable_red_box_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    video = tmp_path / "game.mp4"
    video.write_bytes(b"video")
    workdir = tmp_path / "out"
    workdir.mkdir()
    (workdir / "clips.json").write_text(
        json.dumps({"clips": [{"index": 1, "t": 10.0}]})
    )
    sample = tmp_path / "sample.jpg"
    sample.write_bytes(b"sample")
    profile_dir = tmp_path / "profile"
    player_identity.create_profile(profile_dir, "Player 1", [sample])

    monkeypatch.setattr(player_identity.ffmpeg, "probe_duration", lambda _: 20.0)

    def save_frame(_video, _time, _width, out):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"frame")

    monkeypatch.setattr(player_identity.ffmpeg, "save_frame", save_frame)
    monkeypatch.setattr(
        player_identity,
        "match_image",
        lambda *_: [_match(0.1), _match(0.2, x=100)],
    )
    def draw(_image, _box, out):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"tagged")

    monkeypatch.setattr(player_identity, "_draw_red_box", draw)

    progress = []
    payload = player_identity.suggest_for_clips(
        video, workdir, profile_dir, progress_cb=lambda *args: progress.append(args)
    )
    assert progress[0] == ("appearance", 0.0)
    assert progress[-1] == ("appearance", 1.0)
    assert len(progress) == len(player_identity.FRAME_OFFSETS) + 2
    assert [fraction for _, fraction in progress] == sorted(fraction for _, fraction in progress)

    assert payload["clips"][0]["verdict"] == "confident"
    assert payload["clips"][0]["tagged"] == "player_matches/tagged/clip_001_player1.jpg"
    assert (workdir / player_identity.MATCH_FILENAME).exists()
    assert payload["automatic_eligible"] is False
