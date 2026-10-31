"""Stage orchestration over the on-disk workdir (see docs/ARCHITECTURE.md for the layout)."""
from __future__ import annotations

import json
import math
import shutil
import sys
import tempfile
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from hoopclips import annotations, dataset, doctor, ffmpeg, player_identity, players
from hoopclips.detectors import get_detector
from hoopclips.events import CandidateEvent, load_events, load_video, save_events, video_signature


class PipelineError(ValueError):
    """Expected/input error: bad paths, empty inputs, missing prior stages."""


REEL_ORDER_FILENAME = "reel_order.json"


def confirmed_clips_in_reel_order(workdir: Path) -> list[Path]:
    """Return confirmed clips in the user's saved reel order.

    A saved queue is deliberately best-effort when the workdir has changed outside the
    web UI: missing entries are ignored and newly confirmed clips append in their natural
    order. The write path validates exact membership, so a normal UI reorder remains
    complete and deterministic.
    """
    clips = sorted((Path(workdir) / "confirmed").glob("clip_*.mp4"))
    order_path = Path(workdir) / REEL_ORDER_FILENAME
    if not clips or not order_path.exists():
        return clips
    try:
        payload = json.loads(order_path.read_text())
        indices = payload["indices"]
        if not isinstance(indices, list):
            raise ValueError("indices is not a list")
        saved = [int(index) for index in indices]
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return clips
    by_index = {int(clip.name.split("_")[1]): clip for clip in clips}
    ordered = [by_index.pop(index) for index in saved if index in by_index]
    return ordered + list(by_index.values())


def save_reel_order(workdir: Path, indices: list[int]) -> list[Path]:
    """Persist an exact ordering of the current confirmed clips."""
    workdir = Path(workdir)
    clips = sorted((workdir / "confirmed").glob("clip_*.mp4"))
    available = [int(clip.name.split("_")[1]) for clip in clips]
    if len(indices) != len(available) or len(set(indices)) != len(indices):
        raise PipelineError("reel order must include every confirmed clip exactly once")
    if set(indices) != set(available):
        raise PipelineError("reel order contains a clip that is not confirmed")
    (workdir / REEL_ORDER_FILENAME).write_text(json.dumps({"version": 1, "indices": indices}) + "\n")
    by_index = {int(clip.name.split("_")[1]): clip for clip in clips}
    return [by_index[index] for index in indices]


def detect(video: Path, detector_name: str, workdir: Path,
           progress_cb: Callable[[str, float], None] | None = None,
           **options) -> list[CandidateEvent]:
    report = progress_cb or (lambda *_: None)
    video = Path(video)
    if not video.exists():
        raise PipelineError(f"video not found: {video}")
    # give segmented detectors a stable per-workdir cache dir so repeated runs reuse
    # previously scanned segments (opt-out: pass cache_dir=None explicitly)
    options.setdefault("cache_dir", Path(workdir) / "cache")
    # hand the cb to detectors that can report their own scan progress (rim emits "scan")
    if progress_cb is not None:
        options["progress_cb"] = progress_cb
    detector = get_detector(detector_name)
    events = detector.detect(video, **options)
    if not events:
        raise PipelineError(
            f"no candidate events produced by detector {detector_name!r} — nothing to cut"
        )
    # the rim detector streams its own "scan" progress; instant detectors (manual) have
    # no inner progress, so close their phase with a single detect=1.0
    if detector_name != "rim":
        report("detect", 1.0)
    save_events(events, Path(workdir) / "candidates.json", video=video_signature(video))
    return events


def detect_video_parts(
    videos: list[Path],
    detector_name: str,
    workdir: Path,
    *,
    options_by_part: list[dict],
    output_video: Path,
    progress_cb: Callable[[str, float], None] | None = None,
    **shared_options,
) -> list[CandidateEvent]:
    """Detect each source part with its own options, then save one offset timeline.

    This is primarily for multi-camera/moved-camera rim detection: each source video has
    its own rim rectangle, while downstream cutting still consumes the concatenated
    ``output_video``. Empty parts are valid; only an entirely empty set is an error.
    """
    videos = [Path(video) for video in videos]
    workdir, output_video = Path(workdir), Path(output_video)
    if not videos:
        raise PipelineError("at least one video part is required")
    if len(videos) != len(options_by_part):
        raise PipelineError("each video part must have its own detector options")
    detector = get_detector(detector_name)
    report = progress_cb or (lambda *_: None)
    offset = 0.0
    combined: list[CandidateEvent] = []
    source_parts: list[dict] = []
    for part_index, (video, part_options) in enumerate(
        zip(videos, options_by_part), start=1
    ):
        if not video.exists():
            raise PipelineError(f"video not found: {video}")
        clean_part_options = dict(part_options)
        raw_rims = clean_part_options.pop("rims", None)
        if raw_rims is None:
            raw_rim = clean_part_options.pop("rim", None)
            rims = [raw_rim] if raw_rim else [None]
        else:
            rims = list(raw_rims)
        openings = clean_part_options.pop("openings", None)
        if openings is not None and len(openings) != len(rims):
            raise PipelineError("each hoop must have a matching opening geometry")
        events: list[CandidateEvent] = []
        for rim_index, rim in enumerate(rims, start=1):
            options = {**shared_options, **clean_part_options}
            if rim is not None:
                options["rim"] = rim
            if openings is not None:
                options["opening"] = openings[rim_index - 1]
            options.update(source_part=part_index - 1, hoop_id=rim_index - 1,
                           timeline_offset=offset)
            options.setdefault(
                "cache_dir",
                workdir / "cache" / (
                    # Keep the established first-hoop path so upgrading to two-hoop
                    # scans reuses the expensive timeline already captured for hoop 1.
                    f"{detector_name}_part_{part_index:03d}"
                    if rim_index == 1
                    else f"{detector_name}_part_{part_index:03d}_hoop_{rim_index:02d}"
                ),
            )
            if progress_cb is not None:
                options["progress_cb"] = (
                    lambda phase, fraction, index=part_index, hoop=rim_index:
                    report(
                        phase,
                        ((index - 1) + ((hoop - 1) + fraction) / len(rims))
                        / len(videos),
                    )
                )
            events.extend(detector.detect(video, **options))
        # The same basket can touch both nearby boxes. Merge only near-identical
        # detections; distinct plays several seconds apart must remain separate.
        deduped: list[CandidateEvent] = []
        for event in sorted(events, key=lambda item: item.anchor_t):
            tolerance = (0.25 if deduped and event.verification_status == "verified_make"
                         and deduped[-1].verification_status == "verified_make" else 1.0)
            if deduped and event.anchor_t - deduped[-1].anchor_t <= tolerance and (
                # Distinct physical baskets cannot be one crossing. Legacy detectors
                # without hoop provenance keep their established time-only behavior.
                event.hoop_id is None or deduped[-1].hoop_id is None
                or event.hoop_id == deduped[-1].hoop_id
            ):
                if (event.verification_status == "verified_make", event.confidence) > (
                    deduped[-1].verification_status == "verified_make", deduped[-1].confidence
                ):
                    deduped[-1] = event
            else:
                deduped.append(event)
        events = deduped
        combined.extend(event.offset(offset) for event in events)
        try:
            duration = ffmpeg.probe_duration(video)
        except ffmpeg.FFmpegError as exc:
            raise PipelineError(str(exc)) from exc
        source_parts.append({
            "index": part_index - 1,
            "name": video.name,
            "offset": offset,
            "duration": duration,
            "rim": str(rims[0] or ""),
            "rims": [str(rim) for rim in rims if rim],
            **({"openings": openings} if openings is not None else {}),
        })
        offset += duration
        print(
            f"part {part_index}/{len(videos)}: detected {len(events)} "
            f"candidate event(s) across {len(rims)} hoop box(es)"
        )
    if not combined:
        raise PipelineError(
            f"no candidate events produced by detector {detector_name!r} — nothing to cut"
        )
    report("detect", 1.0)
    save_events(
        combined,
        workdir / "candidates.json",
        video=video_signature(output_video),
    )
    (workdir / "source_parts.json").write_text(json.dumps({
        "version": 1,
        "output_video": output_video.name,
        "parts": source_parts,
    }, indent=2) + "\n")
    return combined


def verify(video: Path, workdir: Path, *, frames: int = 3, model: str | None = None) -> list[CandidateEvent]:
    """Gemini per-candidate verify pass — keep only candidates confirmed as made baskets,
    rewriting candidates.json in place. Leaves it untouched if zero are confirmed."""
    video, workdir = Path(video), Path(workdir)
    if not video.exists():
        raise PipelineError(f"video not found: {video}")
    candidates = workdir / "candidates.json"
    if not candidates.exists():
        raise PipelineError(f"no candidates.json in {workdir} — run detect first")
    from hoopclips.detectors import DetectorError, gemini_verify

    events = load_events(candidates)
    kwargs: dict = {"frames": frames}
    if model:
        kwargs["model"] = model
    try:
        kept = gemini_verify.verify_events(video, events, **kwargs)
    except DetectorError as exc:
        raise PipelineError(str(exc)) from exc
    if not kept:
        raise PipelineError(
            f"Gemini verified 0 of {len(events)} candidate(s) as makes — candidates.json left unchanged"
        )
    save_events(kept, candidates, video=load_video(candidates))
    print(f"verified {len(kept)} of {len(events)} candidate(s) as makes → {candidates}")
    return kept


def cut(video: Path, workdir: Path, pre: float = 4.0, post: float = 4.0,
        progress_cb: Callable[[str, float], None] | None = None) -> list[Path]:
    report = progress_cb or (lambda *_: None)
    video, workdir = Path(video), Path(workdir)
    if not video.exists():
        raise PipelineError(f"video not found: {video}")
    candidates = workdir / "candidates.json"
    if not candidates.exists():
        raise PipelineError(f"no candidates.json in {workdir} — run detect first")
    if not all(math.isfinite(x) and x >= 0 for x in (pre, post)) or pre + post <= 0:
        raise PipelineError("clip padding must be nonnegative with a positive total")

    # preflight: refuse before encoding when the disk is nearly full
    try:
        doctor.check_free_space(workdir, video.stat().st_size, "cut")
    except doctor.DiskSpaceError as exc:
        raise PipelineError(str(exc)) from exc

    try:
        ffmpeg.ffmpeg_path()
        duration = ffmpeg.probe_duration(video)
    except ffmpeg.FFmpegError as exc:
        raise PipelineError(str(exc)) from exc

    # Encode completely before replacing a review set. A failed encode leaves the old
    # review and decisions available; completed staging files also remain recoverable.
    review = Path(tempfile.mkdtemp(prefix="cut-staging-", dir=workdir))
    clips: list[Path] = []
    clip_records: list[dict] = []
    skipped = 0
    events = load_events(candidates)
    total = len(events)
    for i, event in enumerate(events, start=1):
        anchor = event.anchor_t
        if anchor >= duration:
            skipped += 1
            print(f"warning: skipping event {i} at t={event.t:.1f}s — past video end ({duration:.1f}s)")
            continue
        part_start = event.part_start if event.part_start is not None else 0.0
        part_end = event.part_end if event.part_end is not None else duration
        start = max(0.0, part_start, anchor - pre)
        end = min(duration, part_end, anchor + post)
        if end <= start:
            skipped += 1
            continue
        out = review / f"clip_{i:03d}_t{event.t:.1f}.mp4"
        ffmpeg.cut_clip(video, start, end - start, out)
        clips.append(out)
        clip_records.append({"name": out.name, "index": i, "t": event.t,
                              "start": start, "end": end, "pre": pre, "post": post,
                              "anchor_t": anchor, "crossing_t": event.crossing_t,
                              "verification_status": event.verification_status,
                              "proposal_id": event.proposal_id, "source_part": event.source_part,
                              "hoop_id": event.hoop_id,
                              "boundary_truncated": start > anchor - pre or end < anchor + post})
        if total:
            report("cut", i / total)
    if skipped:
        print(f"skipped {skipped} event(s) past the video end")
    if not clips:
        raise PipelineError("all candidate events were outside the video — nothing was cut")
    _install_review(workdir, review, clip_records, video_signature(video))
    clips = [next(p for folder in ("review", "confirmed", "unavailable")
                  if (p := workdir / folder / record["name"]).exists()) for record in clip_records]
    report("cut", 1.0)  # close out the phase even if trailing events were skipped
    print(f"cut {len(clips)} candidate clip(s) into {workdir}")
    return clips


def _install_review(workdir: Path, staging: Path, records: list[dict], signature: dict) -> None:
    """Install derived clips, archiving old media and remapping only unique identities."""
    try:
        old_manifest = json.loads((workdir / "clips.json").read_text())
    except (OSError, ValueError):
        old_manifest = {}
    old_records = old_manifest.get("clips", [])
    old_state = annotations.load_state(workdir)
    mapping = {}
    # A different source or an unidentifiable legacy source must not inherit reviews.
    same_source = old_manifest.get("video") == signature
    for old in old_records:
        matches = [new for new in records if (
            old.get("proposal_id") and old.get("proposal_id") == new.get("proposal_id")
        ) or (same_source and not old.get("proposal_id") and old.get("t") == new["t"]
              and old.get("source_part") == new.get("source_part"))]
        if len(matches) == 1:
            mapping[old["index"]] = matches[0]
    # Do not assign two old decisions to one new event.
    duplicate_targets = {new["index"] for new in mapping.values()
                         if sum(other["index"] == new["index"] for other in mapping.values()) > 1}
    mapping = {old: new for old, new in mapping.items() if new["index"] not in duplicate_targets}
    locations = {}
    for old in old_records:
        for folder in ("confirmed", "unavailable"):
            if (workdir / folder / old["name"]).exists() and old["index"] in mapping:
                locations[mapping[old["index"]]["name"]] = folder
    archive_names = ("review", "confirmed", "unavailable", "clips.json", "reel.mp4")
    if old_records:
        archive_names += ("player_annotations.json", "clip_shooters.json", "ranking.json",
                          "player_matches.json", "clip_players.json", "reel_order.json")
    if any((workdir / name).exists() for name in archive_names):
        archive_root = workdir / "previous-review"
        archive_root.mkdir(exist_ok=True)
        archive = Path(tempfile.mkdtemp(prefix="before-shot-recut-", dir=archive_root))
        for name in archive_names:
            source = workdir / name
            if source.exists():
                source.rename(archive / name)
        (archive / "review_mapping.json").write_text(json.dumps({
            "mapped": {str(old): new["index"] for old, new in mapping.items()},
            "unmapped": [r["index"] for r in old_records if r["index"] not in mapping],
        }, indent=2) + "\n")
        print(f"previous review preserved in {archive}")
    staging.rename(workdir / "review")
    for name, folder in locations.items():
        (workdir / folder).mkdir(exist_ok=True)
        (workdir / "review" / name).rename(workdir / folder / name)
    for namespace in (("scorer_overrides", "target_presence", "target_highlights", "spotlights", "shot_reviews")
                      if old_records else ()):
        old_state[namespace] = {str(mapping[int(index)]["index"]): value
                                for index, value in old_state.get(namespace, {}).items()
                                if int(index) in mapping}
    annotations.save_state(workdir, old_state)
    (workdir / "clips.json").write_text(json.dumps({
        "version": 1, "video": signature, "clips": records,
    }, indent=2) + "\n")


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
    # dedupe while preserving order — '1,1' or overlapping ranges must not move a clip twice
    seen: set[int] = set()
    return [i for i in indices if not (i in seen or seen.add(i))]


DEFAULT_SHOOTER = annotations.PRIMARY_PLAYER_ID  # compatibility alias
SHOOTER_IDS = annotations.SCORER_IDS  # compatibility alias


def clip_shooters_path(workdir: Path) -> Path:
    """Compatibility alias for the versioned player annotation state path."""
    return annotations.state_path(workdir)


def load_clip_shooters(workdir: Path) -> dict[int, str]:
    """Load only deliberate human overrides; missing clips are resolved, not stored."""
    return annotations.scorer_overrides(annotations.load_state(workdir))


def save_clip_shooters(workdir: Path, assignments: dict[int, str]) -> None:
    """Compatibility helper that replaces the deliberate human override map."""
    state = annotations.load_state(workdir)
    state["scorer_overrides"] = {}
    primary_name = state["primary_player"]["name"]
    for index, player in sorted(assignments.items()):
        if player in SHOOTER_IDS:
            state["scorer_overrides"][str(index)] = {
                "player": player,
                "label": annotations.player_label(player, primary_name),
                "source": "human",
            }
    annotations.save_state(workdir, state)


def imported_scorers(workdir: Path) -> dict[int, str]:
    """Return trusted scorer labels carried by input events, keyed by clip index."""
    path = Path(workdir) / "candidates.json"
    if not path.exists():
        return {}
    try:
        return {
            index: event.player
            for index, event in enumerate(load_events(path), start=1)
            if event.player
        }
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def resolve_clip_scorer(
    workdir: Path,
    clip_index: int,
    *,
    state: dict | None = None,
    imported: dict[int, str] | None = None,
) -> dict[str, str]:
    player_state = state if state is not None else annotations.load_state(workdir)
    imported_map = imported if imported is not None else imported_scorers(workdir)
    return annotations.resolve_scorer(
        player_state, clip_index, imported_player=imported_map.get(clip_index, "")
    )


def confirm(
    workdir: Path,
    keep_spec: str,
    *,
    unavailable_spec: str = "",
    deny_spec: str = "",
    scorer_overrides: dict[int, str] | None = None,
    shooters: dict[int, str] | None = None,
    primary_player_name: str | None = None,
    capture_dataset: bool = True,
    dataset_root: Path | None = None,
    venue: str | None = None,
) -> list[Path]:
    """Route reviewed clips and record deliberate human scorer corrections.

    ``deny_spec`` records explicit human negatives without moving their review clips.
    Unreviewed clips are never treated as negative training examples.
    ``keep`` moves to ``confirmed/``. ``unavailable`` moves to ``unavailable/`` and is
    intentionally excluded from both assembly and dataset capture: it is unknown evidence,
    not a non-make. An untouched kept clip resolves to the project Primary player (``p00``),
    unless a trusted imported event supplies a scorer. Only deliberate corrections persist.
    """
    workdir = Path(workdir)
    review = workdir / "review"
    available = sorted(review.glob("clip_*.mp4")) if review.exists() else []
    if not available:
        raise PipelineError(f"no clips in {review} — run cut first")
    by_index = {int(p.name.split("_")[1]): p for p in available}
    keep = _parse_keep(keep_spec, sorted(by_index))
    unavailable = _parse_keep(unavailable_spec, sorted(by_index))
    denied = _parse_keep(deny_spec, sorted(by_index))
    overlap = sorted(set(keep) & set(unavailable))
    if overlap:
        raise PipelineError(f"clips cannot be both kept and unavailable: {overlap}")
    if set(denied) & (set(keep) | set(unavailable)):
        raise PipelineError("denied clips cannot also be kept or unavailable")
    if not keep and not unavailable and not denied:
        raise PipelineError("no clips selected to review")
    missing = sorted((set(keep) | set(unavailable) | set(denied)) - set(by_index))
    if missing:
        raise PipelineError(
            f"no review clip with index {missing[0]} — available: {sorted(by_index)}"
        )
    supplied = scorer_overrides if scorer_overrides is not None else (shooters or {})
    unexpected_overrides = sorted(set(supplied) - set(keep))
    if unexpected_overrides:
        raise PipelineError(
            f"scorer override references clip {unexpected_overrides[0]} that is not kept"
        )
    clean_primary_name = None
    if primary_player_name is not None:
        try:
            clean_primary_name = annotations.validate_primary_name(primary_player_name)
        except annotations.AnnotationError as exc:
            raise PipelineError(str(exc)) from exc
    for index in keep:
        player = supplied.get(index)
        if player is None:
            continue
        if player not in SHOOTER_IDS:
            raise PipelineError(
                f"bad player {player!r} for clip {index} — use p00..p05"
            )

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
    unavailable_dir = workdir / "unavailable"
    unavailable_moved: list[Path] = []
    if unavailable:
        unavailable_dir.mkdir(parents=True, exist_ok=True)
    for index in unavailable:
        clip = by_index.get(index)
        if clip is None:
            raise PipelineError(
                f"no review clip with index {index} — available: {sorted(by_index)}"
            )
        target = unavailable_dir / clip.name
        shutil.move(str(clip), target)
        unavailable_moved.append(target)

    try:
        if clean_primary_name is not None:
            annotations.configure_primary_player(workdir, clean_primary_name)
        player_state = annotations.update_scorer_overrides(
            workdir, supplied, clear_indices=set(unavailable) | set(denied)
        )
        reviews = player_state["shot_reviews"]
        for index in keep + unavailable:
            reviews.pop(str(index), None)
        for index in denied:
            reviews[str(index)] = {"decision": "deny", "source": "human"}
        annotations.save_state(workdir, player_state)
    except annotations.AnnotationError as exc:
        raise PipelineError(str(exc)) from exc

    print(f"confirmed {len(moved)} clip(s) → {confirmed_dir}")
    if denied:
        print(f"recorded {len(denied)} explicitly denied clip(s)")
    if unavailable_moved:
        print(f"set aside {len(unavailable_moved)} unavailable clip(s) → {unavailable_dir}")
    if capture_dataset:
        try:
            imported = imported_scorers(workdir)
            resolved_scorers = {
                int(path.name.split("_")[1]): resolve_clip_scorer(
                    workdir,
                    int(path.name.split("_")[1]),
                    state=player_state,
                    imported=imported,
                )
                for path in sorted(confirmed_dir.glob("clip_*.mp4"))
            }
            counts = dataset.capture(
                workdir, dataset_root=dataset_root, venue=venue,
                # Capture rewrites every confirmed row, so pass every resolved scorer.
                scorers=resolved_scorers,
            )
            root = dataset_root if dataset_root is not None else dataset.dataset_dir()
            print(f"dataset: +{counts['make']} make / +{counts['non_make']} non_make → {root}")
        except Exception as exc:
            print(f"warning: dataset capture skipped: {exc}", file=sys.stderr)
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
        print("next: hoopclips detect --video <game.mp4> --detector manual|gemini ...")
    elif n_review == 0 and n_confirmed == 0:
        print("next: hoopclips cut --video <game.mp4> --workdir ...")
    elif n_confirmed == 0:
        print("next: review the clips, then hoopclips confirm --keep 1,3-5|all")
    else:
        print("next: hoopclips assemble --out reel.mp4 (or confirm more clips)")


def players_scan(video: Path, workdir: Path,
                 progress_cb: Callable[[str, float], None] | None = None) -> dict:
    try:
        roster = players.scan(video, Path(workdir), progress_cb=progress_cb)
    except players.PlayersError as exc:
        raise PipelineError(str(exc)) from exc
    print(f"found {len(roster['players'])} coarse motion/color hint(s) from {roster['basis']}:")
    for player in roster["players"]:
        thumbs = ", ".join(player["thumbnails"]) or "no thumbnail"
        hint = f"  [{player['hint']}]" if player.get("hint") else ""
        print(f"  {player['id']}  {player['color']:<7} {player['share'] * 100:4.0f}% of motion — {thumbs}{hint}")
    print(f"check the hints, then: hoopclips pick --workdir {workdir} --player <cXX|color>")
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
            f"no motion/color hint picked — run: hoopclips pick --workdir {workdir} "
            f"--player <cXX|color>"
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


def associate(video: Path, workdir: Path) -> dict:
    """Score every roster color per candidate event and persist clip→player(s).

    Writes ``clip_players.json``: for each clip the per-color motion shares, the
    presence-hint players (colors ≥ threshold), and any EXACT attributed player carried
    from the input event. This is the single source of truth that ``assemble --player``
    filters on. Runs after `players` (needs the roster) and `detect` (needs candidates);
    does not require `pick` — it scores ALL colors, not just the selected one.
    """
    video, workdir = Path(video), Path(workdir)
    if not video.exists():
        raise PipelineError(f"video not found: {video}")
    try:
        roster = players.load_roster(workdir)
    except players.PlayersError as exc:
        raise PipelineError(str(exc)) from exc
    candidates = workdir / "candidates.json"
    if not candidates.exists():
        raise PipelineError(f"no candidates.json in {workdir} — run detect first")
    events = load_events(candidates)
    try:
        clips = players.associate_events(video, events, roster["players"])
    except players.PlayersError as exc:
        raise PipelineError(str(exc)) from exc
    payload = {
        "version": 1,
        "video": roster.get("video"),
        "roster": [{"id": p["id"], "color": p["color"]} for p in roster["players"]],
        "clips": clips,
    }
    players.save_clip_players(payload, workdir)
    n_attributed = sum(1 for c in clips if c.get("attributed_player"))
    print(f"associated {len(clips)} clip(s) with player presence → "
          f"{players.clip_players_path(workdir)}")
    for clip in clips:
        present = ", ".join(clip["players"]) or "none"
        attr = f"  [attributed: {clip['attributed_player']}]" if clip.get("attributed_player") else ""
        print(f"  {clip['index']:>2}. t={clip['t']:.1f}s  present: {present}{attr}")
    if n_attributed:
        print(f"{n_attributed} clip(s) carry an exact attributed player (reliable path)")
    print(f"next: hoopclips assemble --workdir {workdir} --out reel.mp4 --player <id|color|name>")
    return payload


def match_primary_player(video: Path, workdir: Path, profile: Path, *, progress_cb=None) -> dict:
    """Create review-first Player 1 suggestions for every cut candidate clip."""
    try:
        payload = player_identity.suggest_for_clips(video, workdir, profile, progress_cb=progress_cb)
    except (player_identity.PlayerIdentityError, ffmpeg.FFmpegError) as exc:
        raise PipelineError(str(exc)) from exc
    confident = sum(1 for clip in payload["clips"] if clip["verdict"] == "confident")
    review = len(payload["clips"]) - confident
    print(
        f"matched {len(payload['clips'])} clip(s) for {payload['profile']['name']}: "
        f"{confident} confident, {review} need review → {Path(workdir) / player_identity.MATCH_FILENAME}"
    )
    print(f"red-box previews → {Path(workdir) / 'player_matches' / 'tagged'}")
    return payload


_VERDICT_COLORS = {"likely": "#2e7d32", "unsure": "#b26a00", "unlikely": "#757575"}


def review(workdir: Path) -> Path:
    """Render <workdir>/review.html — every candidate clip on one page, with rank
    verdicts when available and the suggested confirm command ready to copy."""
    workdir = Path(workdir)
    review_dir = workdir / "review"
    clips = sorted(review_dir.glob("clip_*.mp4")) if review_dir.exists() else []
    if not clips:
        raise PipelineError(f"no clips in {review_dir} — run cut first")
    confirmed = sorted((workdir / "confirmed").glob("clip_*.mp4"))
    ranking: dict[int, dict] = {}
    rank_meta: dict | None = None
    ranking_path = workdir / "ranking.json"
    if ranking_path.exists():
        rank_meta = json.loads(ranking_path.read_text())
        ranking = {entry["index"]: entry for entry in rank_meta["events"]}

    out = workdir / "review.html"
    out.write_text(_render_review_page(workdir, clips, confirmed, ranking, rank_meta))
    print(f"review page: {out}")
    print(f"open it, note the keepers, then: hoopclips confirm --workdir {workdir} --keep ...")
    return out


def _render_review_page(
    workdir: Path,
    clips: list[Path],
    confirmed: list[Path],
    ranking: dict[int, dict],
    rank_meta: dict | None,
) -> str:
    import html as html_mod

    def clip_card(clip: Path, badge_text: str, badge_color: str, extra: str = "") -> str:
        name = html_mod.escape(clip.name)
        rel = html_mod.escape(f"{clip.parent.name}/{clip.name}")
        return (
            f'<figure class="clip"><video src="{rel}" controls preload="metadata"></video>'
            f'<figcaption><span class="badge" style="background:{badge_color}">'
            f"{html_mod.escape(badge_text)}</span> {name}{extra}</figcaption></figure>"
        )

    cards = []
    for clip in clips:
        index = int(clip.name.split("_")[1])
        entry = ranking.get(index)
        if entry:
            badge = entry["verdict"]
            color = _VERDICT_COLORS.get(entry["verdict"], "#555")
            extra = f" — score {entry['score']:.2f}"
        else:
            badge, color, extra = f"#{index}", "#555", ""
        cards.append(clip_card(clip, badge, color, extra))

    if ranking:
        likely = [str(i) for i in sorted(ranking) if ranking[i]["verdict"] == "likely"]
        keep_spec = ",".join(likely) if likely else "<indices>"
        player_label = f"{rank_meta['player']} ({rank_meta['color']})" if rank_meta else ""
        rank_note = (f"<p>ranked for player <strong>{html_mod.escape(player_label)}</strong> — "
                     f"likely clips are first candidates to keep</p>")
    else:
        keep_spec = "<indices>"
        rank_note = "<p>no ranking yet — <code>hoopclips rank</code> adds verdict badges</p>"
    keep_cmd = html_mod.escape(f"hoopclips confirm --workdir {workdir} --keep {keep_spec}")

    confirmed_section = ""
    if confirmed:
        confirmed_cards = "".join(clip_card(c, "confirmed", "#1565c0") for c in confirmed)
        confirmed_section = f"<h2>already confirmed ({len(confirmed)})</h2>{confirmed_cards}"

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>hoopclips review</title><style>
body {{ font-family: -apple-system, sans-serif; margin: 1.5rem; background: #fafafa; }}
.clip {{ display: inline-block; margin: 0.5rem; vertical-align: top; }}
.clip video {{ width: 360px; display: block; border-radius: 6px; }}
.clip figcaption {{ font-size: 0.85rem; padding-top: 0.3rem; }}
.badge {{ color: #fff; border-radius: 4px; padding: 0.1rem 0.45rem; font-weight: 600; }}
code {{ background: #eee; padding: 0.2rem 0.5rem; border-radius: 4px; }}
</style></head><body>
<h1>review candidates ({len(clips)})</h1>
{rank_note}
<p>keep the clips that show your player: <code>{keep_cmd}</code><br>
(or drag keeper files to <code>confirmed/</code> by hand)</p>
{"".join(cards)}
{confirmed_section}
</body></html>
"""


def assemble(workdir: Path, out: Path, *, player: str | None = None,
             progress_cb: Callable[[str, float], None] | None = None) -> Path:
    report = progress_cb or (lambda *_: None)
    workdir, out = Path(workdir), Path(out)
    confirmed = confirmed_clips_in_reel_order(workdir)
    if not confirmed:
        raise PipelineError(
            f"no confirmed clips in {workdir / 'confirmed'} — move keepers there "
            f"or use: hoopclips confirm --keep 1,3,..."
        )

    # preflight: refuse before encoding when the disk is nearly full
    total_size = sum(c.stat().st_size for c in confirmed)
    try:
        doctor.check_free_space(out.parent.resolve(), total_size, "assemble")
    except doctor.DiskSpaceError as exc:
        raise PipelineError(str(exc)) from exc

    label = None
    if player is not None:
        wanted = player.strip().lower()
        state = annotations.load_state(workdir)
        if wanted == "p01":
            highlights = state.get("target_highlights", {})
            indices = {
                int(index)
                for index, value in highlights.items()
                if isinstance(value, dict)
                and value.get("player") == "p01"
                and value.get("role") in {"shot", "assist"}
            }
            label = annotations.player_label(
                "p01", state["primary_player"]["name"]
            )
            confirmed = [
                clip for clip in confirmed
                if int(clip.name.split("_")[1]) in indices
            ]
            if not confirmed:
                raise PipelineError(
                    "no confirmed clips tagged as a Player 1 shot or assist — "
                    "review the #15 action role first"
                )
        else:
            imported = imported_scorers(workdir)
            resolved = {
                int(clip.name.split("_")[1]): resolve_clip_scorer(
                    workdir,
                    int(clip.name.split("_")[1]),
                    state=state,
                    imported=imported,
                )
                for clip in confirmed
            }
            indices = {
                index for index, scorer in resolved.items()
                if annotations.scorer_matches(scorer, wanted)
            }
            if indices:
                label = next(resolved[index]["label"] for index in sorted(indices))
            elif wanted in SHOOTER_IDS:
                label = annotations.player_label(
                    wanted, state["primary_player"]["name"]
                )
            else:
                try:
                    roster = players.load_roster(workdir)
                    clip_players = players.load_clip_players(workdir)
                    label, indices = players.resolve_player(
                        roster, clip_players, player
                    )
                except players.PlayersError as exc:
                    raise PipelineError(str(exc)) from exc
            confirmed = [
                clip for clip in confirmed
                if int(clip.name.split("_")[1]) in indices
            ]
            if not confirmed:
                raise PipelineError(
                    f"no confirmed clips associated with player {player!r} "
                    f"({label}) — confirm some of their clips first, or assemble "
                    "without --player"
                )
    total = sum(ffmpeg.probe_duration(c) for c in confirmed)

    def on_us(out_time_us: int) -> None:
        if total > 0:
            report("assemble", min(1.0, (out_time_us / 1e6) / total))

    try:
        ffmpeg.concat_clips(confirmed, out, progress_cb=on_us)
    except ffmpeg.FFmpegError as exc:
        raise PipelineError(str(exc)) from exc
    report("assemble", 1.0)  # final tick (fast -c copy may parse no out_time lines)
    who = f" for {label}" if label else ""
    print(f"assembled {len(confirmed)} clip(s){who} → {out}")
    return out
