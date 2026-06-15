"""Tests for hoopclips.dataset — capture, labeling, idempotent upsert, and relabeling."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from hoopclips.events import CandidateEvent, save_events


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _build_workdir(tmp_path: Path) -> Path:
    """Return a fully-populated workdir with two clips (one confirmed, one in review)."""
    wd = tmp_path / "game_workdir"
    wd.mkdir()

    # candidates.json — two events with video meta
    candidates = wd / "candidates.json"
    save_events(
        [
            CandidateEvent(t=2.0, confidence=0.9, source="audio", note="loud"),
            CandidateEvent(t=5.0, confidence=0.7, source="gemini", note=""),
        ],
        candidates,
        video={"name": "g.mp4", "size": 111, "mtime_ns": 222},
    )

    # clips.json — two clips, both starting at 0.0, pre=8 post=4
    clips_data = {
        "version": 1,
        "clips": [
            {"name": "clip_001_t2.0.mp4", "index": 1, "t": 2.0, "start": 0.0, "pre": 8.0, "post": 4.0},
            {"name": "clip_002_t5.0.mp4", "index": 2, "t": 5.0, "start": 0.0, "pre": 8.0, "post": 4.0},
        ],
    }
    (wd / "clips.json").write_text(json.dumps(clips_data, indent=2) + "\n")

    # confirmed/ and review/ dirs with stub mp4 files
    (wd / "confirmed").mkdir()
    (wd / "review").mkdir()
    (wd / "confirmed" / "clip_001_t2.0.mp4").write_bytes(b"x")
    (wd / "review" / "clip_002_t5.0.mp4").write_bytes(b"x")

    return wd


def _stub_save_frame(monkeypatch) -> None:
    """Replace ffmpeg.save_frame with a stub that writes a 1-byte file."""
    import hoopclips.ffmpeg as ffmpeg_mod

    def _fake_save_frame(video: Path, t: float, width: int, out: Path) -> None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"\x00")

    monkeypatch.setattr(ffmpeg_mod, "save_frame", _fake_save_frame)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_dataset_dir_default(monkeypatch) -> None:
    """dataset_dir() returns Path('dataset') when HOOPCLIPS_DATASET is unset."""
    from hoopclips import dataset

    monkeypatch.delenv("HOOPCLIPS_DATASET", raising=False)
    assert dataset.dataset_dir() == Path("dataset")


def test_dataset_dir_env(monkeypatch) -> None:
    """dataset_dir() returns the env-var path when HOOPCLIPS_DATASET is set."""
    from hoopclips import dataset

    monkeypatch.setenv("HOOPCLIPS_DATASET", "/tmp/my_dataset")
    assert dataset.dataset_dir() == Path("/tmp/my_dataset")


def test_capture_labels_and_rows(tmp_path, monkeypatch) -> None:
    """capture() returns correct counts and writes correctly labelled manifest rows."""
    _stub_save_frame(monkeypatch)
    from hoopclips import dataset

    wd = _build_workdir(tmp_path)
    dataset_root = tmp_path / "ds"

    result = dataset.capture(wd, dataset_root=dataset_root)

    assert result == {"make": 1, "non_make": 1, "uncounted": 0}

    manifest = dataset_root / "manifest.jsonl"
    assert manifest.exists()
    lines = manifest.read_text().splitlines()
    assert len(lines) == 2

    rows = [json.loads(line) for line in lines]
    by_index = {r["event_index"]: r for r in rows}

    # event_index 1 → confirmed → make
    r1 = by_index[1]
    assert r1["label"] == "make"
    assert r1["game_id"] == "g"
    assert r1["video"] == {"name": "g.mp4", "size": 111, "mtime_ns": 222}
    assert r1["detector"] == "audio"
    assert r1["detector_note"] == "loud"
    assert isinstance(r1["frames"], list)
    assert len(r1["frames"]) > 0

    # event_index 2 → review → non_make
    r2 = by_index[2]
    assert r2["label"] == "non_make"
    assert r2["game_id"] == "g"
    assert r2["detector"] == "gemini"

    # frame files must actually exist under dataset_root
    for frame_rel in r1["frames"]:
        assert (dataset_root / frame_rel).exists(), f"missing frame: {frame_rel}"


def test_capture_is_idempotent(tmp_path, monkeypatch) -> None:
    """Calling capture() twice keeps exactly 2 rows (upsert, not append)."""
    _stub_save_frame(monkeypatch)
    from hoopclips import dataset

    wd = _build_workdir(tmp_path)
    dataset_root = tmp_path / "ds"

    dataset.capture(wd, dataset_root=dataset_root)
    dataset.capture(wd, dataset_root=dataset_root)

    manifest = dataset_root / "manifest.jsonl"
    lines = manifest.read_text().splitlines()
    assert len(lines) == 2


def test_capture_reflects_relabel(tmp_path, monkeypatch) -> None:
    """Moving clip_002 from review/ to confirmed/ causes event_index 2 to flip to 'make'."""
    _stub_save_frame(monkeypatch)
    from hoopclips import dataset

    wd = _build_workdir(tmp_path)
    dataset_root = tmp_path / "ds"

    dataset.capture(wd, dataset_root=dataset_root)

    # relabel: move clip_002 from review → confirmed
    src = wd / "review" / "clip_002_t5.0.mp4"
    dst = wd / "confirmed" / "clip_002_t5.0.mp4"
    shutil.move(str(src), dst)

    dataset.capture(wd, dataset_root=dataset_root)

    manifest = dataset_root / "manifest.jsonl"
    lines = manifest.read_text().splitlines()
    assert len(lines) == 2

    rows = [json.loads(line) for line in lines]
    by_index = {r["event_index"]: r for r in rows}
    assert by_index[2]["label"] == "make"


def test_no_video_meta_fallback(tmp_path, monkeypatch) -> None:
    """capture() works when candidates.json has no video block; game_id = workdir.name."""
    _stub_save_frame(monkeypatch)
    from hoopclips import dataset

    wd = _build_workdir(tmp_path)
    dataset_root = tmp_path / "ds"

    # Overwrite candidates.json without video meta
    save_events(
        [
            CandidateEvent(t=2.0, confidence=0.9, source="audio", note="loud"),
            CandidateEvent(t=5.0, confidence=0.7, source="gemini", note=""),
        ],
        wd / "candidates.json",
        video=None,
    )

    result = dataset.capture(wd, dataset_root=dataset_root)
    assert result == {"make": 1, "non_make": 1, "uncounted": 0}

    manifest = dataset_root / "manifest.jsonl"
    lines = manifest.read_text().splitlines()
    assert len(lines) == 2

    rows = [json.loads(line) for line in lines]
    for row in rows:
        assert row["game_id"] == wd.name
        assert row["video"] is None


def test_capture_records_player_attribution(tmp_path, monkeypatch) -> None:
    """An event carrying an exact player label surfaces as the row's `player` field;
    events without one record None."""
    _stub_save_frame(monkeypatch)
    from hoopclips import dataset

    wd = _build_workdir(tmp_path)
    dataset_root = tmp_path / "ds"

    # Rewrite candidates: event 1 attributed to jersey-23, event 2 unattributed
    save_events(
        [
            CandidateEvent(t=2.0, source="manual", note="layup", player="jersey-23"),
            CandidateEvent(t=5.0, source="manual", note=""),
        ],
        wd / "candidates.json",
        video={"name": "g.mp4", "size": 111, "mtime_ns": 222},
    )

    dataset.capture(wd, dataset_root=dataset_root)

    rows = [json.loads(line) for line in (dataset_root / "manifest.jsonl").read_text().splitlines()]
    by_index = {r["event_index"]: r for r in rows}
    assert by_index[1]["player"] == "jersey-23"
    assert by_index[2]["player"] is None


def test_capture_shooters_override_player(tmp_path, monkeypatch) -> None:
    """A per-clip shooter label (set in the web Play-all review UI) becomes the row's
    `player` ground truth, overriding any event.player; it also fills clips that had none."""
    _stub_save_frame(monkeypatch)
    from hoopclips import dataset

    wd = _build_workdir(tmp_path)
    dataset_root = tmp_path / "ds"

    save_events(
        [
            CandidateEvent(t=2.0, source="manual", note="layup", player="jersey-23"),
            CandidateEvent(t=5.0, source="manual", note=""),
        ],
        wd / "candidates.json",
        video={"name": "g.mp4", "size": 111, "mtime_ns": 222},
    )

    dataset.capture(wd, dataset_root=dataset_root, shooters={1: "5", 2: "35"})

    rows = [json.loads(line) for line in (dataset_root / "manifest.jsonl").read_text().splitlines()]
    by_index = {r["event_index"]: r for r in rows}
    assert by_index[1]["player"] == "5"    # shooter override beats event.player "jersey-23"
    assert by_index[2]["player"] == "35"   # shooter fills a clip the event left unattributed


def test_capture_rim_source_samples_make_window(tmp_path, monkeypatch) -> None:
    """IDEA-034 capture-timing fix: rim-source events (the spike LEADS the make by ~0.9 s)
    sample the +0.9 s-centred window so the crops actually contain the ball-through-net;
    manual marks land on the make already → keep the offset-0 window."""
    import hoopclips.ffmpeg as ffmpeg_mod
    from hoopclips import dataset

    calls: list[tuple[str, float]] = []

    def _rec(video, t, width, out) -> None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"\x00")
        calls.append((out.parent.name, round(float(t), 4)))

    monkeypatch.setattr(ffmpeg_mod, "save_frame", _rec)

    wd = _build_workdir(tmp_path)
    save_events(
        [
            CandidateEvent(t=2.0, source="rim", note="auto"),       # clip_001 — spike leads make
            CandidateEvent(t=5.0, source="manual", note="marked"),  # clip_002 — mark is the make
        ],
        wd / "candidates.json",
        video={"name": "g.mp4", "size": 111, "mtime_ns": 222},
    )

    dataset.capture(wd, dataset_root=tmp_path / "ds")

    by_clip: dict[str, list[float]] = {}
    for stem, t in calls:
        by_clip.setdefault(stem, []).append(t)
    # clip_001 (rim, event_offset 2.0) → make window 2.0 + (0.5, 0.9, 1.3)
    assert sorted(by_clip["clip_001_t2.0"]) == [2.5, 2.9, 3.3]
    # clip_002 (manual, event_offset 5.0) → centred on the mark 5.0 + (-0.3, 0.0, 0.3)
    assert sorted(by_clip["clip_002_t5.0"]) == [4.7, 5.0, 5.3]


def test_capture_skips_stale_clip(tmp_path, monkeypatch) -> None:
    """A confirmed clip with no matching event/clip-meta is skipped gracefully."""
    _stub_save_frame(monkeypatch)
    from hoopclips import dataset

    wd = _build_workdir(tmp_path)
    dataset_root = tmp_path / "ds"

    # Stale clip: index 3 has no entry in candidates.json or clips.json
    (wd / "confirmed" / "clip_003_t9.0.mp4").write_bytes(b"x")

    result = dataset.capture(wd, dataset_root=dataset_root)

    # Only the two real clips are captured; the stale one is silently dropped
    assert result == {"make": 1, "non_make": 1, "uncounted": 0}

    manifest = dataset_root / "manifest.jsonl"
    lines = manifest.read_text().splitlines()
    assert len(lines) == 2

    rows = [json.loads(line) for line in lines]
    indices = {r["event_index"] for r in rows}
    assert indices == {1, 2}


# ---------------------------------------------------------------------------
# IDEA-032: the uncounted/ bucket (pre-game/warmup makes)
# ---------------------------------------------------------------------------

def _build_workdir_with_uncounted(tmp_path: Path) -> Path:
    """A workdir with three clips: 1 confirmed (counted make), 2 review (non_make),
    3 uncounted (a real-looking make that doesn't count)."""
    wd = tmp_path / "game_workdir"
    wd.mkdir()
    save_events(
        [
            CandidateEvent(t=2.0, confidence=0.9, source="manual", note="layup"),
            CandidateEvent(t=5.0, confidence=0.7, source="rim", note=""),
            CandidateEvent(t=9.0, confidence=0.8, source="rim", note="warmup"),
        ],
        wd / "candidates.json",
        video={"name": "g.mp4", "size": 111, "mtime_ns": 222},
    )
    clips_data = {
        "version": 1,
        "clips": [
            {"name": "clip_001_t2.0.mp4", "index": 1, "t": 2.0, "start": 0.0, "pre": 8.0, "post": 4.0},
            {"name": "clip_002_t5.0.mp4", "index": 2, "t": 5.0, "start": 0.0, "pre": 8.0, "post": 4.0},
            {"name": "clip_003_t9.0.mp4", "index": 3, "t": 9.0, "start": 0.0, "pre": 8.0, "post": 4.0},
        ],
    }
    (wd / "clips.json").write_text(json.dumps(clips_data, indent=2) + "\n")
    for sub in ("confirmed", "review", "uncounted"):
        (wd / sub).mkdir()
    (wd / "confirmed" / "clip_001_t2.0.mp4").write_bytes(b"x")
    (wd / "review" / "clip_002_t5.0.mp4").write_bytes(b"x")
    (wd / "uncounted" / "clip_003_t9.0.mp4").write_bytes(b"x")
    return wd


def test_capture_uncounted_is_make_with_counted_false(tmp_path, monkeypatch) -> None:
    """THE CRITICAL TEST: an uncounted clip is captured as a positive `make` with
    `counted: false`, and is NEVER labelled `non_make` (which would teach the visual
    make-detector that a genuine ball-through-hoop is not a make)."""
    _stub_save_frame(monkeypatch)
    from hoopclips import dataset

    wd = _build_workdir_with_uncounted(tmp_path)
    dataset_root = tmp_path / "ds"

    result = dataset.capture(wd, dataset_root=dataset_root)
    # 2 makes total (confirmed + uncounted), 1 non_make, 1 of the makes is uncounted
    assert result == {"make": 2, "non_make": 1, "uncounted": 1}

    rows = [json.loads(line) for line in (dataset_root / "manifest.jsonl").read_text().splitlines()]
    by_index = {r["event_index"]: r for r in rows}

    # confirmed clip → make + counted:true
    assert by_index[1]["label"] == "make"
    assert by_index[1]["counted"] is True

    # review clip → non_make + counted:false
    assert by_index[2]["label"] == "non_make"
    assert by_index[2]["counted"] is False

    # uncounted clip → make + counted:false, and NEVER non_make
    assert by_index[3]["label"] == "make", "uncounted must be a positive make, never non_make"
    assert by_index[3]["label"] != "non_make"
    assert by_index[3]["counted"] is False


def test_capture_no_uncounted_dir_is_safe(tmp_path, monkeypatch) -> None:
    """A workdir without an uncounted/ dir still captures cleanly (count is 0)."""
    _stub_save_frame(monkeypatch)
    from hoopclips import dataset

    wd = _build_workdir(tmp_path)  # no uncounted/ dir
    result = dataset.capture(wd, dataset_root=tmp_path / "ds")
    assert result["uncounted"] == 0
