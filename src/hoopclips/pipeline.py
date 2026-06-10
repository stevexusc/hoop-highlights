"""Stage orchestration over the on-disk workdir (see docs/ARCHITECTURE.md for the layout)."""
from __future__ import annotations

import shutil
from pathlib import Path

from hoopclips import ffmpeg
from hoopclips.detectors import get_detector
from hoopclips.events import CandidateEvent, load_events, save_events


class PipelineError(ValueError):
    """Expected/input error: bad paths, empty inputs, missing prior stages."""


def detect(video: Path, detector_name: str, workdir: Path, **options) -> list[CandidateEvent]:
    video = Path(video)
    if not video.exists():
        raise PipelineError(f"video not found: {video}")
    detector = get_detector(detector_name)
    events = detector.detect(video, **options)
    if not events:
        raise PipelineError(
            f"no candidate events produced by detector {detector_name!r} — nothing to cut"
        )
    save_events(events, Path(workdir) / "candidates.json")
    return events


def cut(video: Path, workdir: Path, pre: float = 8.0, post: float = 4.0) -> list[Path]:
    video, workdir = Path(video), Path(workdir)
    if not video.exists():
        raise PipelineError(f"video not found: {video}")
    candidates = workdir / "candidates.json"
    if not candidates.exists():
        raise PipelineError(f"no candidates.json in {workdir} — run detect first")

    try:
        ffmpeg.ffmpeg_path()
        duration = ffmpeg.probe_duration(video)
    except ffmpeg.FFmpegError as exc:
        raise PipelineError(str(exc)) from exc

    review = workdir / "review"
    review.mkdir(parents=True, exist_ok=True)
    clips: list[Path] = []
    skipped = 0
    for i, event in enumerate(load_events(candidates), start=1):
        if event.t > duration:
            skipped += 1
            print(f"warning: skipping event {i} at t={event.t:.1f}s — past video end ({duration:.1f}s)")
            continue
        start = max(0.0, event.t - pre)
        end = min(duration, event.t + post)
        out = review / f"clip_{i:03d}_t{event.t:.1f}.mp4"
        ffmpeg.cut_clip(video, start, end - start, out)
        clips.append(out)
    if skipped:
        print(f"skipped {skipped} event(s) past the video end")
    if not clips:
        raise PipelineError("all candidate events were outside the video — nothing was cut")
    print(f"cut {len(clips)} candidate clip(s) into {review}")
    return clips


def confirm(workdir: Path, keep: list[int]) -> list[Path]:
    workdir = Path(workdir)
    review = workdir / "review"
    available = sorted(review.glob("clip_*.mp4")) if review.exists() else []
    if not available:
        raise PipelineError(f"no clips in {review} — run cut first")
    by_index = {int(p.name.split("_")[1]): p for p in available}
    confirmed_dir = workdir / "confirmed"
    confirmed_dir.mkdir(parents=True, exist_ok=True)
    moved: list[Path] = []
    for index in keep:
        clip = by_index.get(index)
        if clip is None:
            raise PipelineError(
                f"no review clip with index {index} — available: {sorted(by_index)}"
            )
        target = confirmed_dir / clip.name
        shutil.move(str(clip), target)
        moved.append(target)
    print(f"confirmed {len(moved)} clip(s) → {confirmed_dir}")
    return moved


def assemble(workdir: Path, out: Path) -> Path:
    workdir, out = Path(workdir), Path(out)
    confirmed = sorted((workdir / "confirmed").glob("clip_*.mp4"))
    if not confirmed:
        raise PipelineError(
            f"no confirmed clips in {workdir / 'confirmed'} — move keepers there "
            f"or use: hoopclips confirm --keep 1,3,..."
        )
    try:
        ffmpeg.concat_clips(confirmed, out)
    except ffmpeg.FFmpegError as exc:
        raise PipelineError(str(exc)) from exc
    print(f"assembled {len(confirmed)} clip(s) → {out}")
    return out
