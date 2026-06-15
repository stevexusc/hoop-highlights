"""Tests for hoopclips.cleanup — the disk-cleanup logic behind ``hoopclips clean``.

These never touch a real workdir: every test builds a synthetic fixture under pytest's
``tmp_path`` with dummy media + a dataset/labels.csv corpus, then asserts the corpus
survives, the right bytes are accounted/freed, and re-runs are idempotent.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hoopclips import cleanup


def _write(path: Path, size: int) -> Path:
    """Create *path* (and parents) with *size* bytes of filler."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    """A synthetic finished-run workdir: derived media + source videos + the corpus."""
    wd = tmp_path / "out"
    wd.mkdir()
    # Derived media (always-safe tier).
    _write(wd / "review" / "clip_001.mp4", 100)
    _write(wd / "review" / "clip_002.mp4", 100)
    _write(wd / "confirmed" / "clip_001.mp4", 200)
    _write(wd / "players" / "p01_red_1.png", 50)
    _write(wd / "cache" / "rim_scan.json", 30)
    _write(wd / "reel.mp4", 500)
    _write(wd / "reel.concat.txt", 10)
    _write(wd / "merged.mp4", 400)
    _write(wd / "proxy.mp4", 300)
    _write(wd / "abort.part", 25)
    # Tiny metadata kept by default (not in any delete tier).
    _write(wd / "candidates.json", 40)
    _write(wd / "clips.json", 40)
    # Source videos (only removed with --videos).
    _write(wd / "GAME_0001.MP4", 9000)
    _write(wd / "game_long.mp4", 1000)
    # The precious corpus — must NEVER be deleted.
    _write(wd / "dataset" / "manifest.jsonl", 60)
    _write(wd / "dataset" / "clip_001" / "f00.png", 70)
    _write(wd / "labels.csv", 15)
    return wd


# --- planning -------------------------------------------------------------------------

def test_default_plan_excludes_videos_metadata_and_corpus(workdir: Path):
    plan = cleanup.build_plan(workdir, include_videos=False)
    paths = {item.path.name for item in plan.items}
    # Derived media included.
    assert "review" in paths and "confirmed" in paths
    assert "players" in paths and "cache" in paths
    assert {"reel.mp4", "reel.concat.txt", "merged.mp4", "proxy.mp4", "abort.part"} <= paths
    # Source videos, metadata, and corpus NOT included by default.
    assert "GAME_0001.MP4" not in paths
    assert "game_long.mp4" not in paths
    assert "candidates.json" not in paths
    assert "clips.json" not in paths
    assert "dataset" not in paths
    assert "labels.csv" not in paths


def test_default_plan_byte_total(workdir: Path):
    plan = cleanup.build_plan(workdir, include_videos=False)
    # 100+100 (review) +200 (confirmed) +50 (players) +30 (cache)
    # +500 +10 (reel) +400 (merged) +300 (proxy) +25 (part) = 1715
    assert plan.total_bytes == 1715
    cats = plan.by_category()
    assert cats["clips"] == 400  # review (200) + confirmed (200)
    assert cats["reel"] == 510
    assert cats["merged"] == 400
    assert cats["proxy"] == 300
    assert cats["players"] == 50
    assert cats["cache"] == 30
    assert cats["temp"] == 25


def test_videos_tier_adds_source_videos(workdir: Path):
    plan = cleanup.build_plan(workdir, include_videos=True)
    paths = {item.path.name for item in plan.items}
    assert "GAME_0001.MP4" in paths and "game_long.mp4" in paths
    # merged.mp4 is derived, must not be miscounted as a source video.
    assert plan.by_category()["source-video"] == 10000
    # dataset/labels.csv STILL excluded even at the videos tier.
    assert "dataset" not in paths and "labels.csv" not in paths


def test_default_plan_notes_kept_videos_and_corpus(workdir: Path):
    plan = cleanup.build_plan(workdir, include_videos=False)
    joined = " ".join(plan.notes)
    assert "source video" in joined and "--videos" in joined
    assert "dataset" in joined


# --- deletion -------------------------------------------------------------------------

def test_apply_deletes_derived_keeps_corpus(workdir: Path):
    plan = cleanup.build_plan(workdir, include_videos=False)
    freed = cleanup.apply(plan)
    assert freed == 1715
    # Derived gone.
    assert not (workdir / "review").exists()
    assert not (workdir / "confirmed").exists()
    assert not (workdir / "reel.mp4").exists()
    assert not (workdir / "merged.mp4").exists()
    assert not (workdir / "proxy.mp4").exists()
    assert not (workdir / "abort.part").exists()
    # Corpus + metadata + source videos survive.
    assert (workdir / "dataset" / "manifest.jsonl").read_bytes() == b"x" * 60
    assert (workdir / "dataset" / "clip_001" / "f00.png").exists()
    assert (workdir / "labels.csv").exists()
    assert (workdir / "candidates.json").exists()
    assert (workdir / "GAME_0001.MP4").exists()
    assert (workdir / "game_long.mp4").exists()


def test_apply_videos_tier_removes_source_videos_keeps_corpus(workdir: Path):
    plan = cleanup.build_plan(workdir, include_videos=True)
    freed = cleanup.apply(plan)
    assert freed == 1715 + 10000
    assert not (workdir / "GAME_0001.MP4").exists()
    assert not (workdir / "game_long.mp4").exists()
    # Corpus STILL there.
    assert (workdir / "dataset").exists()
    assert (workdir / "labels.csv").exists()


def test_idempotent_second_run_frees_nothing(workdir: Path):
    cleanup.apply(cleanup.build_plan(workdir, include_videos=True))
    plan2 = cleanup.build_plan(workdir, include_videos=True)
    assert plan2.total_bytes == 0
    assert cleanup.apply(plan2) == 0
    # Corpus survived two passes.
    assert (workdir / "dataset" / "manifest.jsonl").exists()
    assert (workdir / "labels.csv").exists()


# --- hard guard -----------------------------------------------------------------------

def test_apply_refuses_protected_item(workdir: Path):
    # Inject a protected path into a plan (simulating an upstream bug) → must refuse.
    bad = cleanup.CleanupPlan(workdir=workdir)
    bad.items.append(cleanup.CleanupItem(workdir / "dataset", "clips", 100))
    with pytest.raises(cleanup.CleanupError):
        cleanup.apply(bad)
    assert (workdir / "dataset").exists()  # untouched


def test_is_protected_paths(workdir: Path):
    assert cleanup._is_protected(workdir / "dataset")
    assert cleanup._is_protected(workdir / "dataset" / "clip_001" / "f00.png")
    assert cleanup._is_protected(workdir / "labels.csv")
    assert cleanup._is_protected(workdir / "benchmarks" / "results" / "x.json")
    assert not cleanup._is_protected(workdir / "review" / "clip_001.mp4")
    assert not cleanup._is_protected(workdir / "reel.mp4")


# --- workdir discovery ----------------------------------------------------------------

def test_find_workdirs_root_and_children(tmp_path: Path):
    root = tmp_path / "games"
    root.mkdir()
    _write(root / "g1" / "reel.mp4", 10)
    _write(root / "g2" / "candidates.json", 10)
    (root / "dataset").mkdir()  # excluded by name
    _write(root / "dataset" / "manifest.jsonl", 10)
    (root / "notawork").mkdir()  # no artifacts → excluded
    found = {p.name for p in cleanup.find_workdirs(root)}
    assert found == {"g1", "g2"}


def test_find_workdirs_includes_root_when_it_is_a_workdir(workdir: Path):
    found = cleanup.find_workdirs(workdir)
    assert workdir.resolve() in {p.resolve() for p in found}


# --- missing / odd inputs -------------------------------------------------------------

def test_missing_workdir_plan_is_empty_with_note(tmp_path: Path):
    plan = cleanup.build_plan(tmp_path / "nope")
    assert plan.items == []
    assert any("does not exist" in n for n in plan.notes)


def test_build_plan_rejects_file_workdir(tmp_path: Path):
    f = tmp_path / "file.mp4"
    f.write_bytes(b"x")
    with pytest.raises(cleanup.CleanupError):
        cleanup.build_plan(f)


# --- top-level clean() orchestration --------------------------------------------------

def test_clean_dry_run_does_not_delete(workdir: Path, capsys):
    freed = cleanup.clean(workdir, delete=False, include_videos=True)
    assert freed == 1715 + 10000
    assert (workdir / "review").exists()  # dry run: nothing removed
    assert (workdir / "GAME_0001.MP4").exists()
    out = capsys.readouterr().out
    assert "DRY RUN" in out


def test_clean_delete_frees_and_reports(workdir: Path, capsys):
    freed = cleanup.clean(workdir, delete=True, include_videos=False)
    assert freed == 1715
    assert not (workdir / "review").exists()
    assert (workdir / "dataset").exists()
    out = capsys.readouterr().out
    assert "freed" in out
