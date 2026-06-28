"""Stage orchestration over the on-disk workdir (see docs/ARCHITECTURE.md for the layout)."""
from __future__ import annotations

import json
import shutil
import sys
from collections.abc import Callable
from pathlib import Path

from hoopclips import dataset, doctor, ffmpeg, players
from hoopclips.detectors import get_detector
from hoopclips.events import CandidateEvent, load_events, load_video, save_events, video_signature


class PipelineError(ValueError):
    """Expected/input error: bad paths, empty inputs, missing prior stages."""


# Clip padding by CUT SOURCE, chosen by the CALLER (CLI / webapp) and passed to cut() as
# pre/post args — NOT a per-detector dict inside cut() (IDEA-017 deliberately rejected that;
# cut()'s own defaults stay 4.0/1.0, the manual values). This is a flat 2-way split:
#
#   AUTO (rim detector): the event time is the ball-arrives-at-the-rim moment, which LEADS
#   the make by ~0.9 s (IDEA-001 frame audit, event−make −0.9…+0.1 s). 3 s pre trims the
#   over-long lead-in (the rim event already leads), 2 s post captures the ball going
#   through (with 1 s post the make at ~T+0.9 left only ~0.1 s and the through-the-rim
#   was cut off).
#   MANUAL: the user marks AT the made-basket moment, so the make has already happened at
#   the mark — favour the lead-up with 4 s pre / 1 s post.
AUTO_PADDING = (3.0, 2.0)    # rim / auto-detected events
MANUAL_PADDING = (4.0, 1.0)  # manually marked events (== cut() defaults)

# Detector sources whose events get the AUTO padding. Everything else (manual, gemini,
# stub, …) gets MANUAL padding — these are user/scorekeeper marks at the make moment.
_AUTO_SOURCES = frozenset({"rim"})


def padding_for_source(source: str | None) -> tuple[float, float]:
    """(pre, post) for a cut whose events came from *source*.

    Auto detectors that LEAD the make (rim) get AUTO_PADDING (3 s pre / 2 s post); manual
    and other mark-at-the-make sources get MANUAL_PADDING (4 s pre / 1 s post). The caller
    passes the result straight into :func:`cut` — cut() itself stays source-agnostic.
    """
    return AUTO_PADDING if source in _AUTO_SOURCES else MANUAL_PADDING


def candidates_source(workdir: Path) -> str | None:
    """The detector source recorded on the first candidate event, or ``None``.

    Lets the standalone ``cut`` command pick per-source padding without a ``--detector``
    flag: it reads the source the detect stage already stamped onto candidates.json.
    Returns ``None`` if there are no candidates (caller then falls back to MANUAL_PADDING).
    """
    candidates = Path(workdir) / "candidates.json"
    if not candidates.exists():
        return None
    events = load_events(candidates)
    return events[0].source if events else None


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


def cut(video: Path, workdir: Path, pre: float = 4.0, post: float = 1.0,
        progress_cb: Callable[[str, float], None] | None = None) -> list[Path]:
    report = progress_cb or (lambda *_: None)
    video, workdir = Path(video), Path(workdir)
    if not video.exists():
        raise PipelineError(f"video not found: {video}")
    candidates = workdir / "candidates.json"
    if not candidates.exists():
        raise PipelineError(f"no candidates.json in {workdir} — run detect first")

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

    review = workdir / "review"
    review.mkdir(parents=True, exist_ok=True)
    clips: list[Path] = []
    clip_records: list[dict] = []
    skipped = 0
    events = load_events(candidates)
    total = len(events)
    for i, event in enumerate(events, start=1):
        if event.t > duration:
            skipped += 1
            print(f"warning: skipping event {i} at t={event.t:.1f}s — past video end ({duration:.1f}s)")
            continue
        start = max(0.0, event.t - pre)
        end = min(duration, event.t + post)
        out = review / f"clip_{i:03d}_t{event.t:.1f}.mp4"
        ffmpeg.cut_clip(video, start, end - start, out)
        clips.append(out)
        clip_records.append({"name": out.name, "index": i, "t": event.t,
                              "start": start, "pre": pre, "post": post})
        if total:
            report("cut", i / total)
    if skipped:
        print(f"skipped {skipped} event(s) past the video end")
    if not clips:
        raise PipelineError("all candidate events were outside the video — nothing was cut")
    (workdir / "clips.json").write_text(
        json.dumps({"version": 1, "clips": clip_records}, indent=2) + "\n"
    )
    report("cut", 1.0)  # close out the phase even if trailing events were skipped
    print(f"cut {len(clips)} candidate clip(s) into {review}")
    return clips


def _parse_keep(spec: str, available: list[int], *, arg: str = "--keep") -> list[int]:
    """Parse an index spec: 'all', single indices, and ranges — e.g. '1-3,5'.

    *arg* names the originating flag (``--keep`` or ``--uncounted``) so error messages
    point at the right option.
    """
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
                raise PipelineError(f"bad {arg} range {token!r} — expected e.g. 1-3") from None
            if end < start:
                raise PipelineError(f"bad {arg} range {token!r} — end before start")
            indices.extend(range(start, end + 1))
        else:
            try:
                indices.append(int(token))
            except ValueError:
                raise PipelineError(
                    f"bad {arg} value {token!r} — use indices, ranges or 'all' (e.g. 1,3-5)"
                ) from None
    # dedupe while preserving order — '1,1' or overlapping ranges must not move a clip twice
    seen: set[int] = set()
    return [i for i in indices if not (i in seen or seen.add(i))]


def confirm(
    workdir: Path,
    keep_spec: str,
    *,
    uncounted_spec: str | None = None,
    capture_dataset: bool = True,
    dataset_root: Path | None = None,
    venue: str | None = None,
    shooters: dict[int, str] | None = None,
) -> list[Path]:
    """Route reviewed clips: ``keep`` → ``confirmed/`` (counted makes), ``uncounted`` →
    ``uncounted/`` (real-looking makes that don't count toward the game — e.g. warmup /
    pre-game shots). Clips left in ``review/`` (neither kept nor uncounted) stay implicitly
    denied. Then capture the dataset.

    A pre-game make is *visually* a real basket, so it must NEVER become a ``non_make``
    negative (that would teach the make-detector a genuine ball-through-hoop is not a make).
    Routing it to its own ``uncounted/`` bucket keeps it out of ``review/`` before capture,
    and ``dataset.capture`` records it as a positive ``make`` with ``counted: false``.

    Returns the clips moved into ``confirmed/`` (the counted keepers), preserving the prior
    return contract — uncounted moves are not included.
    """
    workdir = Path(workdir)
    review = workdir / "review"
    available = sorted(review.glob("clip_*.mp4")) if review.exists() else []
    if not available:
        raise PipelineError(f"no clips in {review} — run cut first")
    by_index = {int(p.name.split("_")[1]): p for p in available}
    keep = _parse_keep(keep_spec, sorted(by_index)) if keep_spec.strip() else []
    uncounted = (
        _parse_keep(uncounted_spec, sorted(by_index), arg="--uncounted")
        if uncounted_spec and uncounted_spec.strip()
        else []
    )

    # A clip is either a counted keeper OR set aside as uncounted, never both.
    clash = sorted(set(keep) & set(uncounted))
    if clash:
        raise PipelineError(
            f"clip(s) {clash} are in both --keep and --uncounted — a clip is either a "
            f"counted keeper or uncounted, not both"
        )

    def _move(indices: list[int], dest: Path, arg: str) -> list[Path]:
        dest.mkdir(parents=True, exist_ok=True)
        out: list[Path] = []
        for index in indices:
            clip = by_index.get(index)
            if clip is None:
                raise PipelineError(
                    f"no review clip with index {index} ({arg}) — "
                    f"available: {sorted(by_index)}"
                )
            target = dest / clip.name
            shutil.move(str(clip), target)
            out.append(target)
        return out

    # Move uncounted first so those clips are out of review/ before capture runs and never
    # get labelled non_make; then move the counted keepers into confirmed/.
    uncounted_moved = _move(uncounted, workdir / "uncounted", "--uncounted")
    moved = _move(keep, workdir / "confirmed", "--keep")
    print(f"confirmed {len(moved)} clip(s) → {workdir / 'confirmed'}")
    if uncounted_moved:
        print(f"set aside {len(uncounted_moved)} uncounted clip(s) → {workdir / 'uncounted'}")
    if capture_dataset:
        try:
            counts = dataset.capture(workdir, dataset_root=dataset_root, venue=venue,
                                     shooters=shooters)
            root = dataset_root if dataset_root is not None else dataset.dataset_dir()
            print(
                f"dataset: +{counts['make']} make "
                f"(incl. {counts['uncounted']} uncounted) "
                f"/ +{counts['non_make']} non_make → {root}"
            )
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
    n_uncounted = len(list((workdir / "uncounted").glob("clip_*.mp4")))

    print(f"workdir: {workdir}")
    print(f"  {n_candidates} candidate event(s) detected")
    print(f"  {n_review} clip(s) awaiting review")
    print(f"  {n_confirmed} confirmed clip(s)")
    if n_uncounted:
        print(f"  {n_uncounted} uncounted clip(s) (pre-game/warmup makes — not in the reel)")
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
    print(f"found {len(roster['players'])} moving player color(s) from {roster['basis']}:")
    for player in roster["players"]:
        thumbs = ", ".join(player["thumbnails"]) or "no thumbnail"
        hint = f"  [{player['hint']}]" if player.get("hint") else ""
        print(f"  {player['id']}  {player['color']:<7} {player['share'] * 100:4.0f}% of motion — {thumbs}{hint}")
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
    confirmed = sorted((workdir / "confirmed").glob("clip_*.mp4"))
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
        try:
            roster = players.load_roster(workdir)
            clip_players = players.load_clip_players(workdir)
            label, indices = players.resolve_player(roster, clip_players, player)
        except players.PlayersError as exc:
            raise PipelineError(str(exc)) from exc
        confirmed = [c for c in confirmed if int(c.name.split("_")[1]) in indices]
        if not confirmed:
            raise PipelineError(
                f"no confirmed clips associated with player {player!r} ({label}) — "
                f"confirm some of their clips first, or assemble without --player"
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


def assemble_many(
    workdirs: "list[Path]", out: Path,
    *, progress_cb: Callable[[str, float], None] | None = None,
) -> Path:
    """Concatenate confirmed clips across MANY session workdirs into one reel (in the given
    workdir order, then clip index within each). Used by the multi-video combined reel."""
    report = progress_cb or (lambda *_: None)
    out = Path(out)
    clips: list[Path] = []
    for wd in workdirs:
        clips.extend(sorted((Path(wd) / "confirmed").glob("clip_*.mp4")))
    if not clips:
        raise PipelineError(
            "no confirmed clips in any session — keep some clips first, then assemble"
        )

    total_size = sum(c.stat().st_size for c in clips)
    try:
        doctor.check_free_space(out.parent.resolve(), total_size, "assemble")
    except doctor.DiskSpaceError as exc:
        raise PipelineError(str(exc)) from exc

    total = sum(ffmpeg.probe_duration(c) for c in clips)

    def on_us(out_time_us: int) -> None:
        if total > 0:
            report("assemble", min(1.0, (out_time_us / 1e6) / total))

    try:
        ffmpeg.concat_clips(clips, out, progress_cb=on_us)
    except ffmpeg.FFmpegError as exc:
        raise PipelineError(str(exc)) from exc
    report("assemble", 1.0)
    print(f"assembled {len(clips)} clip(s) from {len(workdirs)} session(s) → {out}")
    return out
