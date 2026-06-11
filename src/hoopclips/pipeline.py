"""Stage orchestration over the on-disk workdir (see docs/ARCHITECTURE.md for the layout)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from hoopclips import ffmpeg, players
from hoopclips.detectors import get_detector
from hoopclips.events import CandidateEvent, load_events, save_events


class PipelineError(ValueError):
    """Expected/input error: bad paths, empty inputs, missing prior stages."""


def detect(video: Path, detector_name: str, workdir: Path, **options) -> list[CandidateEvent]:
    video = Path(video)
    if not video.exists():
        raise PipelineError(f"video not found: {video}")
    detector = get_detector(detector_name)
    options.setdefault("cache_dir", Path(workdir) / "cache")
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


def _parse_keep(spec: str, available: list[int]) -> list[int]:
    """Parse a keep spec: 'all', single indices, and ranges — e.g. '1-3,5'."""
    spec = spec.strip().lower()
    if spec == "all":
        return available
    indices: list[int] = []
    for token in spec.split(","):
        token = token.strip()
        if not token:
            continue
        if "-" in token:
            low, _, high = token.partition("-")
            try:
                start, end = int(low), int(high)
            except ValueError:
                raise PipelineError(f"bad --keep range {token!r} — expected e.g. 1-3") from None
            if end < start:
                raise PipelineError(f"bad --keep range {token!r} — end before start")
            indices.extend(range(start, end + 1))
        else:
            try:
                indices.append(int(token))
            except ValueError:
                raise PipelineError(
                    f"bad --keep value {token!r} — use indices, ranges or 'all' (e.g. 1,3-5)"
                ) from None
    return indices


def confirm(workdir: Path, keep_spec: str) -> list[Path]:
    workdir = Path(workdir)
    review = workdir / "review"
    available = sorted(review.glob("clip_*.mp4")) if review.exists() else []
    if not available:
        raise PipelineError(f"no clips in {review} — run cut first")
    by_index = {int(p.name.split("_")[1]): p for p in available}
    keep = _parse_keep(keep_spec, sorted(by_index))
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


def status(workdir: Path) -> None:
    """Report pipeline progress from the workdir state and suggest the next step."""
    workdir = Path(workdir)
    candidates = workdir / "candidates.json"
    n_candidates = len(load_events(candidates)) if candidates.exists() else 0
    n_review = len(list((workdir / "review").glob("clip_*.mp4")))
    n_confirmed = len(list((workdir / "confirmed").glob("clip_*.mp4")))

    print(f"workdir: {workdir}")
    print(f"  {n_candidates} candidate event(s) detected")
    print(f"  {n_review} clip(s) awaiting review")
    print(f"  {n_confirmed} confirmed clip(s)")
    if n_candidates == 0:
        print("next: hoopclips detect --video <game.mp4> --detector manual|audio|gemini ...")
    elif n_review == 0 and n_confirmed == 0:
        print("next: hoopclips cut --video <game.mp4> --workdir ...")
    elif n_confirmed == 0:
        print("next: review the clips, then hoopclips confirm --keep 1,3-5|all")
    else:
        print("next: hoopclips assemble --out reel.mp4 (or confirm more clips)")


def players_scan(video: Path, workdir: Path) -> dict:
    try:
        roster = players.scan(video, Path(workdir))
    except players.PlayersError as exc:
        raise PipelineError(str(exc)) from exc
    print(f"found {len(roster['players'])} moving player color(s) from {roster['basis']}:")
    for player in roster["players"]:
        thumbs = ", ".join(player["thumbnails"]) or "no thumbnail"
        print(f"  {player['id']}  {player['color']:<7} {player['share'] * 100:4.0f}% of motion — {thumbs}")
    print(f"check the thumbnails, then: hoopclips pick --workdir {workdir} --player <id|color>")
    return roster


def pick(workdir: Path, key: str, name: str | None = None) -> dict:
    try:
        roster = players.pick(Path(workdir), key, name=name)
    except players.PlayersError as exc:
        raise PipelineError(str(exc)) from exc
    selected = next(p for p in roster["players"] if p["id"] == roster["selected"])
    label = f"{selected['id']} ({selected['color']})"
    if name:
        label += f" as {name}"
    print(f"picked {label}")
    print(f"next: hoopclips rank --video <game.mp4> --workdir {workdir}")
    return roster


def rank(video: Path, workdir: Path) -> dict:
    video, workdir = Path(video), Path(workdir)
    if not video.exists():
        raise PipelineError(f"video not found: {video}")
    try:
        roster = players.load_roster(workdir)
    except players.PlayersError as exc:
        raise PipelineError(str(exc)) from exc
    if not roster.get("selected"):
        raise PipelineError(
            f"no player picked — run: hoopclips pick --workdir {workdir} --player <id|color>"
        )
    candidates = workdir / "candidates.json"
    if not candidates.exists():
        raise PipelineError(f"no candidates.json in {workdir} — run detect first")
    selected = next(p for p in roster["players"] if p["id"] == roster["selected"])
    try:
        ranked = players.rank_events(video, load_events(candidates), selected["color"])
    except players.PlayersError as exc:
        raise PipelineError(str(exc)) from exc
    payload = {"version": 1, "player": selected["id"], "color": selected["color"],
               "events": ranked}
    (workdir / "ranking.json").write_text(json.dumps(payload, indent=2) + "\n")
    for entry in ranked:
        print(f"  {entry['index']:>2}. t={entry['t']:.1f}s  {entry['verdict']:<8} "
              f"({selected['color']} motion share {entry['score']:.2f})")
    likely = [str(e["index"]) for e in ranked if e["verdict"] == "likely"]
    if likely:
        print(f"suggested: hoopclips confirm --workdir {workdir} --keep {','.join(likely)}")
    else:
        print(f"no likely events — review {workdir / 'review'} and confirm manually")
    return payload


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
