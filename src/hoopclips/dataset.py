"""Dataset capture: label clips as make/non_make and write a manifest for training.

Public surface
--------------
dataset_dir() -> Path
    Resolves the dataset root from $HOOPCLIPS_DATASET or 'dataset'.

capture(workdir, *, dataset_root=None, frames=DEFAULT_FRAMES,
        width=DEFAULT_WIDTH, venue=None, scorers=None) -> dict[str, int]
    Scans confirmed/ and explicitly denied review/ clips in *workdir*, extracts frame crops, and
    upserts rows into <dataset_root>/manifest.jsonl.
    Returns {"make": <n>, "non_make": <n>} for rows captured this call.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from hoopclips import annotations, ffmpeg, events as events_mod

# ---------------------------------------------------------------------------
# Module constants
# ---------------------------------------------------------------------------

DATASET_ENV = "HOOPCLIPS_DATASET"
VENUE_ENV = "HOOPCLIPS_VENUE"
DEFAULT_FRAMES = 3
DEFAULT_WIDTH = 320
FRAME_OFFSETS = (-0.3, 0.0, 0.3)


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
    scorers: dict[int, dict[str, str]] | None = None,
    shooters: dict[int, str] | None = None,
) -> dict[str, int]:
    """Capture labeled frame crops from a confirmed workdir and upsert into the manifest.

    Parameters
    ----------
    workdir:
        Pipeline workdir containing ``candidates.json``, ``clips.json``,
        ``confirmed/``, and ``review/``.
    dataset_root:
        Root of the dataset tree.  Defaults to ``dataset_dir()``.
    frames:
        How many frame offsets to sample per clip (up to ``len(FRAME_OFFSETS)``).
    width:
        Width in pixels for downscaled PNG crops (height is proportional).
    venue:
        Optional venue label written to each row.  Falls back to
        ``$HOOPCLIPS_VENUE`` if unset.
    scorers:
        Optional resolved ``clip_index -> {player,label,source}`` attribution. Source is
        one of ``default``, ``human``, or ``imported``. The legacy ``shooters`` mapping
        remains accepted for callers that have not migrated.

    Returns
    -------
    dict with keys ``"make"`` and ``"non_make"`` counting rows captured this call.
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
    # Collect positives (confirmed) and explicitly denied negatives. Mere presence
    # in review/ means pending review, including candidates hidden by a UI filter.
    # ------------------------------------------------------------------
    confirmed_dir = workdir / "confirmed"
    review_dir = workdir / "review"
    denied = annotations.load_state(workdir)["shot_reviews"]

    positives: list[tuple[Path, str]] = [
        (p, "make")
        for p in (sorted(confirmed_dir.glob("clip_*.mp4")) if confirmed_dir.exists() else [])
    ]
    negatives: list[tuple[Path, str]] = [
        (p, "non_make")
        for p in (sorted(review_dir.glob("clip_*.mp4")) if review_dir.exists() else [])
        if denied.get(str(_clip_index(p))) == {"decision": "deny", "source": "human"}
    ]
    all_clips = positives + negatives

    # ------------------------------------------------------------------
    # Build new manifest rows
    # ------------------------------------------------------------------
    new_rows: list[dict[str, Any]] = []
    offsets = FRAME_OFFSETS[:frames]
    resolved_venue = venue if venue is not None else os.environ.get(VENUE_ENV)

    for clip_path, label in all_clips:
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

        event_offset = clip_meta.get("anchor_t", event.anchor_t) - clip_meta["start"]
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

        scorer = (scorers or {}).get(clip_index)
        if scorer is None and (shooters or {}).get(clip_index):
            player = (shooters or {})[clip_index]
            scorer = {"player": player, "label": player, "source": "human"}
        if scorer is None and event.player:
            scorer = {
                "player": event.player,
                "label": event.player,
                "source": "imported",
            }

        row: dict[str, Any] = {
            "game_id": game_id,
            "video": video,
            "event_index": clip_index,
            "t": event.t,
            "label": label,
            "detector": event.source,
            "detector_confidence": event.confidence,
            "detector_note": event.note,
            # ``player`` remains as a compatibility projection. New consumers use the
            # provenance-bearing scorer object and keep spotlight/presence independent.
            "player": scorer["player"] if scorer else None,
            "player_source": scorer["source"] if scorer else None,
            "scorer": scorer,
            "target_presence": None,
            "target_highlight": None,
            "spotlight": None,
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

    existing_rows: list[dict[str, Any]] = []
    if manifest_path.exists():
        for line in manifest_path.read_text().splitlines():
            line = line.strip()
            if line:
                existing_rows.append(json.loads(line))

    # Refresh the current game's complete labelled snapshot. This also removes stale
    # negatives when a denial becomes unavailable/unreviewed, without touching other games.
    identity = (video["size"], video["mtime_ns"]) if video else (game_id,)
    kept = [r for r in existing_rows if _key(r)[:-1] != identity]
    final_rows = kept + new_rows

    content = "\n".join(json.dumps(r, separators=(",", ":")) for r in final_rows)
    manifest_path.write_text(content + "\n" if content else "")

    # ------------------------------------------------------------------
    # Count and return
    # ------------------------------------------------------------------
    make_count = sum(1 for r in new_rows if r["label"] == "make")
    non_make_count = sum(1 for r in new_rows if r["label"] == "non_make")
    return {"make": make_count, "non_make": non_make_count}


def _clip_index(path: Path) -> int | None:
    try:
        return int(path.name.split("_")[1])
    except (ValueError, IndexError):
        return None
