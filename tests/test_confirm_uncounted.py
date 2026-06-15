"""IDEA-032: the "Not counted" third confirm option.

Covers pipeline.confirm routing review/ clips into uncounted/ (a real-looking make that
doesn't count toward the game — warmup / pre-game), the keep/uncounted mutual-exclusion
guard, status surfacing the uncounted count, assemble excluding uncounted clips, _reset
clearing the bucket, and the CLI --uncounted flag.

The dataset-label honesty (uncounted → make+counted:false, NEVER non_make) is asserted in
tests/test_dataset.py::test_capture_uncounted_is_make_with_counted_false.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from hoopclips import pipeline


def _detect_and_cut(game_video: Path, workdir: Path, times: list[float]) -> None:
    """detect (manual) + cut so there are review/ clips to route."""
    ts = workdir / "times.csv"
    ts.write_text("\n".join(f"{t}" for t in times) + "\n")
    pipeline.detect(game_video, "manual", workdir, timestamps=ts)
    pipeline.cut(game_video, workdir, pre=1.0, post=1.0)


def _names(d: Path) -> set[str]:
    return {p.name for p in d.glob("clip_*.mp4")} if d.exists() else set()


def test_confirm_routes_uncounted_to_its_own_dir(game_video, tmp_path) -> None:
    """--keep moves to confirmed/, --uncounted moves to uncounted/, the rest stays in
    review/ (implicit deny). The three buckets are disjoint."""
    wd = tmp_path / "wd"
    wd.mkdir()
    _detect_and_cut(game_video, wd, [2.0, 5.0, 8.0])  # 3 review clips: indices 1,2,3

    pipeline.confirm(wd, "1", uncounted_spec="3", capture_dataset=False)

    assert _names(wd / "confirmed") == {"clip_001_t2.0.mp4"}
    assert _names(wd / "uncounted") == {"clip_003_t8.0.mp4"}
    # index 2 was neither kept nor uncounted → stays under review (implicit deny)
    assert _names(wd / "review") == {"clip_002_t5.0.mp4"}


def test_confirm_uncounted_only_no_keep(game_video, tmp_path) -> None:
    """A clip can be set aside as uncounted with no keepers at all (empty --keep)."""
    wd = tmp_path / "wd"
    wd.mkdir()
    _detect_and_cut(game_video, wd, [2.0, 5.0])

    moved = pipeline.confirm(wd, "", uncounted_spec="1,2", capture_dataset=False)

    assert moved == []  # confirm() returns only the counted keepers
    assert _names(wd / "confirmed") == set()
    assert _names(wd / "uncounted") == {"clip_001_t2.0.mp4", "clip_002_t5.0.mp4"}
    assert _names(wd / "review") == set()


def test_confirm_keep_and_uncounted_overlap_rejected(game_video, tmp_path) -> None:
    """A clip can't be both a counted keeper and uncounted; the overlap is rejected and
    NO clips are moved (the guard runs before any move)."""
    wd = tmp_path / "wd"
    wd.mkdir()
    _detect_and_cut(game_video, wd, [2.0, 5.0])

    with pytest.raises(pipeline.PipelineError, match="both"):
        pipeline.confirm(wd, "1,2", uncounted_spec="2", capture_dataset=False)

    # nothing moved — both clips remain in review/
    assert _names(wd / "review") == {"clip_001_t2.0.mp4", "clip_002_t5.0.mp4"}
    assert _names(wd / "confirmed") == set()
    assert _names(wd / "uncounted") == set()


def test_assemble_excludes_uncounted(game_video, tmp_path) -> None:
    """assemble reads confirmed/ only, so an uncounted clip never lands in the reel."""
    from hoopclips import ffmpeg

    wd = tmp_path / "wd"
    wd.mkdir()
    _detect_and_cut(game_video, wd, [2.0, 5.0])
    pipeline.confirm(wd, "1", uncounted_spec="2", capture_dataset=False)

    out = wd / "reel.mp4"
    pipeline.assemble(wd, out)
    assert out.exists()

    # The reel must be the single confirmed clip's duration, not include the uncounted one.
    confirmed = sorted((wd / "confirmed").glob("clip_*.mp4"))
    assert len(confirmed) == 1
    reel_dur = ffmpeg.probe_duration(out)
    clip_dur = ffmpeg.probe_duration(confirmed[0])
    assert reel_dur == pytest.approx(clip_dur, abs=0.5)


def test_status_reports_uncounted(game_video, tmp_path, capsys) -> None:
    """status() surfaces an uncounted count when the bucket is non-empty."""
    wd = tmp_path / "wd"
    wd.mkdir()
    _detect_and_cut(game_video, wd, [2.0, 5.0])
    pipeline.confirm(wd, "1", uncounted_spec="2", capture_dataset=False)
    capsys.readouterr()  # drop confirm's prints

    pipeline.status(wd)
    out = capsys.readouterr().out
    assert "1 uncounted clip(s)" in out


def test_reset_workdir_clears_uncounted(tmp_path) -> None:
    """_reset_workdir removes the uncounted/ bucket along with review/ and confirmed/."""
    from hoopclips.webapp import server

    wd = tmp_path / "wd"
    (wd / "uncounted").mkdir(parents=True)
    (wd / "uncounted" / "clip_001.mp4").write_bytes(b"x")
    server._reset_workdir(wd)
    assert not (wd / "uncounted").exists()
    assert wd.exists()


# ---------------------------------------------------------------------------
# CLI surface
# ---------------------------------------------------------------------------

def test_cli_uncounted_flag(game_video, tmp_path, invoke) -> None:
    """`hoopclips confirm --uncounted` routes clips to uncounted/ (with dataset capture)."""
    wd = tmp_path / "wd"
    wd.mkdir()
    _detect_and_cut(game_video, wd, [2.0, 5.0])

    code, out, err = invoke(["confirm", "--workdir", wd, "--keep", "1", "--uncounted", "2"])
    assert code == 0, err
    assert {p.name for p in (wd / "confirmed").glob("clip_*.mp4")} == {"clip_001_t2.0.mp4"}
    assert {p.name for p in (wd / "uncounted").glob("clip_*.mp4")} == {"clip_002_t5.0.mp4"}
    # the summary line reports the uncounted subset
    assert "uncounted" in out


def test_cli_confirm_requires_keep_or_uncounted(game_video, tmp_path, invoke) -> None:
    """With neither --keep nor --uncounted, confirm is an input error (exit 2)."""
    wd = tmp_path / "wd"
    wd.mkdir()
    _detect_and_cut(game_video, wd, [2.0])

    code, out, err = invoke(["confirm", "--workdir", wd])
    assert code == 2
    assert "nothing to confirm" in err
