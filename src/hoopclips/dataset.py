"""Dataset capture: label clips as make/non_make (+ a counted flag) and write a manifest
for training.

Public surface
--------------
dataset_dir() -> Path
    Resolves the dataset root from $HOOPCLIPS_DATASET or 'dataset'.

capture(workdir, *, dataset_root=None, frames=DEFAULT_FRAMES,
        width=DEFAULT_WIDTH, venue=None) -> dict[str, int]
    Scans confirmed/, uncounted/ and review/ in *workdir*, extracts frame crops,
    and upserts rows into <dataset_root>/manifest.jsonl.
    Returns {"make": <n>, "non_make": <n>, "uncounted": <n>} for rows captured this
    call ("uncounted" is a subset of "make" — those rows carry ``counted: false``).

Manifest label/`counted` semantics
-----------------------------------
Each row carries ``label`` (``make`` | ``non_make``) and ``counted`` (bool: "does this
count toward the game score?"):

- confirmed/ clip  → ``make``,     ``counted: true``   (a real, counted basket)
- uncounted/ clip  → ``make``,     ``counted: false``  (visually a make, but pre-game /
                                                         warmup — does not count)
- review/ clip     → ``non_make``, ``counted: false``  (left under review = denied)

A pre-game make is *visually* a real ball-through-hoop, so it is captured as a positive
``make`` (preserving the make signal for the visual detector) but flagged
``counted: false`` so any game-scoring consumer filters it out. It is NEVER ``non_make``.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from hoopclips import ffmpeg, events as events_mod

# ---------------------------------------------------------------------------
# Module constants
# ---------------------------------------------------------------------------

DATASET_ENV = "HOOPCLIPS_DATASET"
VENUE_ENV = "HOOPCLIPS_VENUE"
DEFAULT_FRAMES = 3
DEFAULT_WIDTH = 320
FRAME_OFFSETS = (-0.3, 0.0, 0.3)
# Rim-detected events fire ~0.9 s BEFORE the ball goes through the hoop (the rim spike LEADS
# the make — see rim.py / pipeline.py AUTO_PADDING; the IDEA-001/026 lead-time). Sampling at
# offset 0 captures the ball still mid-flight, so make/non_make crops look identical and a
# detector can't learn the outcome (IDEA-034 measured ROC-AUC ~0.54 on the mistimed crops;
# re-sampling at the make moment recovered it to ~0.84). So rim-source events sample a window
# centred on the make (~+0.9 s); manual marks land on the make already → keep offset 0.
RIM_FRAME_OFFSETS = (0.5, 0.9, 1.3)
# Detector sources whose spike LEADS the make (mirror pipeline._AUTO_SOURCES).
_LEAD_SOURCES = frozenset({"rim"})


# ---------------------------------------------------------------------------
# Public helpers
# ---------------------------------------------------------------------------

def dataset_dir() -> Path:
    """Return the dataset root: ``$HOOPCLIPS_DATASET`` if set, else ``Path("dataset")``."""
    val = os.environ.get(DATASET_ENV)
    return Path(val) if val else Path("dataset")


# ---------------------------------------------------------------------------
# Core capture function
# ---------------------------------------------------------------------------

def capture(
    workdir: Path | str,
    *,
    dataset_root: Path | str | None = None,
    frames: int = DEFAULT_FRAMES,
    width: int = DEFAULT_WIDTH,
    venue: str | None = None,
    shooters: dict[int, str] | None = None,
) -> dict[str, int]:
    """Capture labeled frame crops from a confirmed workdir and upsert into the manifest.

    Parameters
    ----------
    workdir:
        Pipeline workdir containing ``candidates.json``, ``clips.json``,
        ``confirmed/``, ``uncounted/`` and ``review/``.
    dataset_root:
        Root of the dataset tree.  Defaults to ``dataset_dir()``.
    frames:
        How many frame offsets to sample per clip (up to ``len(FRAME_OFFSETS)``).
    width:
        Width in pixels for downscaled PNG crops (height is proportional).
    venue:
        Optional venue label written to each row.  Falls back to
        ``$HOOPCLIPS_VENUE`` if unset.

    Returns
    -------
    dict with keys ``"make"``, ``"non_make"`` and ``"uncounted"`` counting rows captured
    this call. ``"uncounted"`` is a subset of ``"make"`` (those rows carry
    ``counted: false``).
    """
    workdir = Path(workdir)
    dataset_root = Path(dataset_root) if dataset_root is not None else dataset_dir()

    # ------------------------------------------------------------------
    # Read candidates.json and clips.json
    # ------------------------------------------------------------------
    candidates_path = workdir / "candidates.json"
    clips_path = workdir / "clips.json"

    all_events = events_mod.load_events(candidates_path)
    video = events_mod.load_video(candidates_path)

    clips_data = json.loads(clips_path.read_text())
    # Build index→event map (1-based, matching the cut stage's enumeration)
    index_to_event: dict[int, events_mod.CandidateEvent] = {
        i: ev for i, ev in enumerate(all_events, start=1)
    }
    # Build index→clip-meta map
    index_to_clip: dict[int, dict] = {
        clip["index"]: clip for clip in clips_data["clips"]
    }

    # ------------------------------------------------------------------
    # Derive game identity
    # ------------------------------------------------------------------
    game_id = Path(video["name"]).stem if video else workdir.name

    # ------------------------------------------------------------------
    # Collect labelled clips from the three buckets. Each entry is
    # (path, label, counted): confirmed/ → counted makes, uncounted/ → makes that don't
    # count (pre-game/warmup — captured as positives but flagged counted=false, NEVER
    # non_make), review/ → non_make negatives (left under review = denied).
    # ------------------------------------------------------------------
    confirmed_dir = workdir / "confirmed"
    uncounted_dir = workdir / "uncounted"
    review_dir = workdir / "review"

    def _glob(d: Path) -> list[Path]:
        return sorted(d.glob("clip_*.mp4")) if d.exists() else []

    positives: list[tuple[Path, str, bool]] = [
        (p, "make", True) for p in _glob(confirmed_dir)
    ]
    uncounted: list[tuple[Path, str, bool]] = [
        (p, "make", False) for p in _glob(uncounted_dir)
    ]
    negatives: list[tuple[Path, str, bool]] = [
        (p, "non_make", False) for p in _glob(review_dir)
    ]
    all_clips = positives + uncounted + negatives

    # ------------------------------------------------------------------
    # Build new manifest rows
    # ------------------------------------------------------------------
    new_rows: list[dict[str, Any]] = []
    resolved_venue = venue if venue is not None else os.environ.get(VENUE_ENV)

    for clip_path, label, counted in all_clips:
        try:
            clip_index = int(clip_path.name.split("_")[1])
        except (ValueError, IndexError):
            # Manually-renamed file that doesn't match clip_NNN_*.mp4 — skip it
            continue
        event = index_to_event.get(clip_index)
        clip_meta = index_to_clip.get(clip_index)
        if event is None or clip_meta is None:
            # If either is missing, skip — defensive against stale files
            continue

        event_offset = event.t - clip_meta["start"]
        # Sample at the make moment: rim-source spikes lead the make by ~0.9 s, so those
        # events use the +0.9 s-centred window; manual marks land on the make → offset 0.
        offsets = (RIM_FRAME_OFFSETS if event.source in _LEAD_SOURCES else FRAME_OFFSETS)[:frames]
        frame_paths: list[str] = []

        clip_stem = clip_path.stem
        for n, off in enumerate(offsets):
            frame_t = max(0.0, event_offset + off)
            out = dataset_root / game_id / clip_stem / f"f{n:02d}.png"
            try:
                ffmpeg.save_frame(clip_path, frame_t, width, out)
                frame_paths.append(out.relative_to(dataset_root).as_posix())
            except ffmpeg.FFmpegError:
                # Best-effort: skip frames that fail
                continue

        row: dict[str, Any] = {
            "game_id": game_id,
            "video": video,
            "event_index": clip_index,
            "t": event.t,
            "label": label,
            # Does this clip count toward the game score? Pre-game/warmup makes are still
            # positive makes (counted=false) so the visual detector keeps the make signal,
            # while game-scoring consumers filter on counted. non_make is never counted.
            "counted": counted,
            "detector": event.source,
            "detector_confidence": event.confidence,
            "detector_note": event.note,
            # Exact attribution: a per-clip shooter label set in the web Play-all review UI
            # wins; otherwise the event's own player (manual-detector player column), else None.
            "player": (shooters.get(clip_index) if shooters else None) or event.player or None,
            "frames": frame_paths,
            "venue": resolved_venue,
            "captured_at": datetime.now(timezone.utc).isoformat(),
        }
        new_rows.append(row)

    # ------------------------------------------------------------------
    # Upsert into manifest.jsonl
    # ------------------------------------------------------------------
    dataset_root.mkdir(parents=True, exist_ok=True)
    manifest_path = dataset_root / "manifest.jsonl"

    def _key(row: dict[str, Any]) -> tuple:
        vid = row.get("video")
        if vid:
            return (vid["size"], vid["mtime_ns"], row["event_index"])
        return (row["game_id"], row["event_index"])

    new_keys = {_key(r) for r in new_rows}

    existing_rows: list[dict[str, Any]] = []
    if manifest_path.exists():
        for line in manifest_path.read_text().splitlines():
            line = line.strip()
            if line:
                existing_rows.append(json.loads(line))

    # Keep existing rows whose key is NOT being replaced
    kept = [r for r in existing_rows if _key(r) not in new_keys]
    final_rows = kept + new_rows

    content = "\n".join(json.dumps(r, separators=(",", ":")) for r in final_rows)
    manifest_path.write_text(content + "\n" if content else "")

    # ------------------------------------------------------------------
    # Count and return
    # ------------------------------------------------------------------
    make_count = sum(1 for r in new_rows if r["label"] == "make")
    non_make_count = sum(1 for r in new_rows if r["label"] == "non_make")
    # uncounted is the subset of makes flagged counted=false (pre-game/warmup baskets)
    uncounted_count = sum(
        1 for r in new_rows if r["label"] == "make" and not r["counted"]
    )
    return {
        "make": make_count,
        "non_make": non_make_count,
        "uncounted": uncounted_count,
    }
