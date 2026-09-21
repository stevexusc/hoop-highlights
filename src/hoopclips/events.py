"""Candidate event model and candidates.json (de)serialization."""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class CandidateEvent:
    """A moment a detector believes is a made basket. `t` is seconds from video start.

    `player` is an *exact* attribution carried by the input (a scorekeeper/jersey label) —
    NOT a CV guess. It is empty unless the source supplied it (e.g. the manual detector's
    player column). When set it overrides the motion-share presence hint for this clip.
    """

    t: float
    label: str = "made_basket"
    confidence: float = 1.0
    source: str = "manual"
    note: str = ""
    player: str = ""
    # t stays the original proposal/import time, including after automatic refinement.
    crossing_t: float | None = None
    verification_status: str = "unverified"
    proposal_id: str = ""
    source_part: int | None = None
    hoop_id: int | None = None
    part_start: float | None = None
    part_end: float | None = None

    @property
    def anchor_t(self) -> float:
        """Clip anchor; trusted manual timestamps are never automatically moved."""
        if (self.source == "rim" and self.verification_status == "verified_make"
                and self.crossing_t is not None and math.isfinite(self.crossing_t)):
            return self.crossing_t
        return self.t

    def offset(self, seconds: float) -> CandidateEvent:
        """Move all source-local timestamps to the merged timeline exactly once."""
        from dataclasses import replace
        return replace(self, t=self.t + seconds, **{
            field: getattr(self, field) + seconds if getattr(self, field) is not None else None
            for field in ("crossing_t", "part_start", "part_end")
        })


def video_signature(video: Path) -> dict:
    """Return a stable identity dict for *video* derived from its filesystem metadata."""
    video = Path(video)
    stat = video.stat()
    return {"name": video.name, "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


def save_events(events: list[CandidateEvent], path: Path, video: dict | None = None) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict = {"version": 1, "events": [asdict(e) for e in sorted(events, key=lambda e: e.t)]}
    if video is not None:
        payload["video"] = video
    path.write_text(json.dumps(payload, indent=2) + "\n")


def load_events(path: Path) -> list[CandidateEvent]:
    data = json.loads(Path(path).read_text())
    return [CandidateEvent(**item) for item in data["events"]]


def load_video(path: Path) -> dict | None:
    """Return the video identity dict stored in *path*, or ``None`` if absent."""
    data = json.loads(Path(path).read_text())
    return data.get("video")


def parse_timecode(raw: str) -> float:
    """Parse '95.5', 'mm:ss(.ms)' or 'h:mm:ss(.ms)' into seconds."""
    text = raw.strip()
    if not text:
        raise ValueError("empty timecode")
    parts = text.split(":")
    if len(parts) == 1:
        return float(parts[0])
    if len(parts) in (2, 3):
        seconds = 0.0
        for part in parts:
            seconds = seconds * 60 + float(part)
        return seconds
    raise ValueError(f"unrecognized timecode: {raw!r}")
