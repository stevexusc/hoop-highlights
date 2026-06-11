"""Player roster, pick, and rank — research-honest attribution support.

Automatic "who scored" attribution is unsolved (research SOTA ≈ 4.6 %), so this module
does only what works reliably on fixed-camera footage: find the distinct *moving*
clothing colors by frame differencing (pure stdlib over small ffmpeg-extracted PPM
frames), show the human thumbnail evidence, and rank candidate events by the picked
color's share of motion. A color roster merges same-colored players, and rank is a
presence hint, not attribution — the human confirm step stays the precision filter.
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from hoopclips import ffmpeg
from hoopclips.events import CandidateEvent

ANALYSIS_WIDTH = 160     # frames are scaled to this width before differencing
PAIR_GAP = 0.5           # seconds between the two frames of a differencing pair
DIFF_THRESHOLD = 60      # sum of per-channel abs deltas that counts as "moved"
MIN_SHARE = 0.05         # a roster color needs at least this share of all motion
MIN_PIXELS = 30          # ...and at least this many moving pixels in total
LIKELY_SHARE = 0.20      # rank verdict thresholds on the picked color's motion share
UNLIKELY_SHARE = 0.05
THUMB_PAD = 8            # analysis-resolution pixels of padding around a thumbnail crop
THUMBS_PER_PLAYER = 3    # thumbnail evidence from the N highest-motion sample times
SMALL_OBJECT_FRACTION = 0.15  # bbox min-dim under this share of frame height in EVERY
                              # sample → "possibly the ball" hint
BALL_HINT = "small object — possibly the ball, not a player"


class PlayersError(ValueError):
    """Expected/input error in the players workflow (CLI exit code 2)."""


def color_name(r: int, g: int, b: int) -> str:
    """Coarse human color name — hue buckets, plus black/gray/white for low chroma."""
    high, low = max(r, g, b), min(r, g, b)
    if high < 50:
        return "black"
    if high - low < 32:
        return "white" if high > 190 else "gray"
    span = high - low
    if high == r:
        hue = (60.0 * (g - b) / span) % 360.0
    elif high == g:
        hue = 60.0 * (b - r) / span + 120.0
    else:
        hue = 60.0 * (r - g) / span + 240.0
    for limit, name in ((15, "red"), (45, "orange"), (70, "yellow"), (170, "green"),
                        (200, "teal"), (255, "blue"), (290, "purple"), (345, "pink")):
        if hue < limit:
            return name
    return "red"


def _diff_colors(
    frame_a: tuple[int, int, bytes], frame_b: tuple[int, int, bytes]
) -> tuple[Counter, dict[str, list[int]], dict[str, list[int]]]:
    """Count moving pixels per color name between two same-sized frames.

    Returns (counts, bounding boxes [x0,y0,x1,y1], rgb sums [r,g,b,n]) keyed by color
    name, with the frame's dominant color (the court/background) removed — uncovered
    background pixels also register as motion and would otherwise swamp the roster.
    """
    width, height, raw_a = frame_a
    _, _, raw_b = frame_b
    counts: Counter = Counter()
    boxes: dict[str, list[int]] = {}
    rgb_sums: dict[str, list[int]] = {}
    frame_colors: Counter = Counter()
    for y in range(height):
        row = y * width * 3
        for x in range(width):
            i = row + x * 3
            r, g, b = raw_b[i], raw_b[i + 1], raw_b[i + 2]
            name = color_name(r, g, b)
            frame_colors[name] += 1
            delta = abs(raw_a[i] - r) + abs(raw_a[i + 1] - g) + abs(raw_a[i + 2] - b)
            if delta < DIFF_THRESHOLD:
                continue
            counts[name] += 1
            box = boxes.setdefault(name, [x, y, x, y])
            box[0], box[1] = min(box[0], x), min(box[1], y)
            box[2], box[3] = max(box[2], x), max(box[3], y)
            sums = rgb_sums.setdefault(name, [0, 0, 0, 0])
            sums[0] += r
            sums[1] += g
            sums[2] += b
            sums[3] += 1
    background = frame_colors.most_common(1)[0][0]
    counts.pop(background, None)
    boxes.pop(background, None)
    rgb_sums.pop(background, None)
    return counts, boxes, rgb_sums


def _frame_pair(video: Path, t: float, duration: float):
    t0 = min(max(t, 0.2), max(0.2, duration - PAIR_GAP - 0.3))
    frame_a, frame_b = ffmpeg.extract_frame_pair(video, t0, PAIR_GAP, ANALYSIS_WIDTH)
    return frame_a, frame_b, t0


def scan(video: Path, workdir: Path, samples: int = 8) -> dict:
    """Build the roster of distinct moving colors → players.json + thumbnail evidence.

    Samples frame pairs at candidate event times when candidates.json exists (that is
    where attribution matters), else uniformly across the video.
    """
    video, workdir = Path(video), Path(workdir)
    if not video.exists():
        raise PlayersError(f"video not found: {video}")
    try:
        duration = ffmpeg.probe_duration(video)
        src_w, src_h = ffmpeg.probe_dimensions(video)
    except ffmpeg.FFmpegError as exc:
        raise PlayersError(str(exc)) from exc

    candidates = workdir / "candidates.json"
    if candidates.exists():
        from hoopclips.events import load_events

        times = [event.t for event in load_events(candidates)]
        basis = f"{len(times)} candidate event time(s)"
    else:
        times = [duration * (i + 1) / (samples + 1) for i in range(samples)]
        basis = f"{samples} uniform sample time(s)"

    totals: Counter = Counter()
    rgb_totals: dict[str, list[int]] = {}
    samples: dict[str, list[tuple[int, float, list[int], int, int]]] = {}
    for t in times:
        try:
            frame_a, frame_b, t0 = _frame_pair(video, t, duration)
        except ffmpeg.FFmpegError:
            continue
        counts, boxes, rgb_sums = _diff_colors(frame_a, frame_b)
        for name, count in counts.items():
            totals[name] += count
            acc = rgb_totals.setdefault(name, [0, 0, 0, 0])
            for channel in range(4):
                acc[channel] += rgb_sums[name][channel]
            samples.setdefault(name, []).append(
                (count, t0 + PAIR_GAP, boxes[name], frame_a[0], frame_a[1])
            )

    total_motion = sum(totals.values())
    if not total_motion:
        raise PlayersError(
            f"no motion found in {video.name} at the sampled times — cannot build a roster"
        )
    kept = [
        (name, count)
        for name, count in totals.most_common()
        if count / total_motion >= MIN_SHARE and count >= MIN_PIXELS
    ]
    if not kept:
        raise PlayersError(
            f"motion in {video.name} has no distinct color clusters — cannot build a roster"
        )

    players = []
    for i, (name, count) in enumerate(kept, start=1):
        player_id = f"p{i:02d}"
        # thumbnail evidence from the highest-motion sample times — one frame was not
        # enough to tell a jersey from the ball or a shadow on real footage
        top = sorted(samples[name], key=lambda s: s[0], reverse=True)[:THUMBS_PER_PLAYER]
        thumbnails = []
        for k, (_, t_thumb, (x0, y0, x1, y1), analysis_w, _) in enumerate(top, start=1):
            scale = src_w / analysis_w
            x = max(0, int((x0 - THUMB_PAD) * scale))
            y = max(0, int((y0 - THUMB_PAD) * scale))
            w = min(src_w - x, int((x1 - x0 + 1 + 2 * THUMB_PAD) * scale))
            h = min(src_h - y, int((y1 - y0 + 1 + 2 * THUMB_PAD) * scale))
            thumb_rel = f"players/{player_id}_{name}_{k}.png"
            try:
                ffmpeg.save_frame_crop(video, t_thumb, x, y, w, h, workdir / thumb_rel)
                thumbnails.append(thumb_rel)
            except ffmpeg.FFmpegError:
                continue
        # honest small-object hint: hinted only when EVERY sample's bbox is small — a
        # union spanning several same-colored players is large and stays unhinted
        largest_min_dim = max(
            min(x1 - x0 + 1, y1 - y0 + 1)
            for _, _, (x0, y0, x1, y1), _, _ in samples[name]
        )
        analysis_h = samples[name][0][4]
        hint = BALL_HINT if largest_min_dim < SMALL_OBJECT_FRACTION * analysis_h else None
        r_sum, g_sum, b_sum, n = rgb_totals[name]
        players.append(
            {
                "id": player_id,
                "color": name,
                "rgb": [r_sum // n, g_sum // n, b_sum // n],
                "share": round(count / total_motion, 3),
                "thumbnails": thumbnails,
                "hint": hint,
            }
        )

    roster = {"version": 1, "video": video.name, "basis": basis,
              "players": players, "selected": None}
    save_roster(roster, workdir)
    return roster


def roster_path(workdir: Path) -> Path:
    return Path(workdir) / "players.json"


def load_roster(workdir: Path) -> dict:
    path = roster_path(workdir)
    if not path.exists():
        raise PlayersError(
            f"no players.json in {workdir} — run: hoopclips players --video <game.mp4> "
            f"--workdir {workdir}"
        )
    return json.loads(path.read_text())


def save_roster(roster: dict, workdir: Path) -> None:
    roster_path(workdir).parent.mkdir(parents=True, exist_ok=True)
    roster_path(workdir).write_text(json.dumps(roster, indent=2) + "\n")


def pick(workdir: Path, key: str, name: str | None = None) -> dict:
    """Record which roster player the reel is for. `key` is a roster id or color."""
    roster = load_roster(workdir)
    wanted = key.strip().lower()
    match = next(
        (p for p in roster["players"]
         if p["id"].lower() == wanted or p["color"].lower() == wanted),
        None,
    )
    if match is None:
        available = ", ".join(f"{p['id']} ({p['color']})" for p in roster["players"])
        raise PlayersError(f"unknown player {key!r} — available: {available}")
    roster["selected"] = match["id"]
    if name:
        roster["selected_name"] = name
    save_roster(roster, workdir)
    return roster


def rank_events(video: Path, events: list[CandidateEvent], color: str) -> list[dict]:
    """Score each event by the picked color's share of motion in frames around it."""
    video = Path(video)
    try:
        duration = ffmpeg.probe_duration(video)
    except ffmpeg.FFmpegError as exc:
        raise PlayersError(str(exc)) from exc
    ranked = []
    for index, event in enumerate(events, start=1):
        shares = []
        for offset in (-1.0, 0.0, 1.0):
            t = event.t + offset
            if t < 0.0 or t > duration - PAIR_GAP:
                continue
            try:
                frame_a, frame_b, _ = _frame_pair(video, t, duration)
            except ffmpeg.FFmpegError:
                continue
            counts, _, _ = _diff_colors(frame_a, frame_b)
            total = sum(counts.values())
            shares.append(counts.get(color, 0) / total if total else 0.0)
        score = sum(shares) / len(shares) if shares else 0.0
        if score >= LIKELY_SHARE:
            verdict = "likely"
        elif score <= UNLIKELY_SHARE:
            verdict = "unlikely"
        else:
            verdict = "unsure"
        ranked.append({"index": index, "t": event.t,
                       "score": round(score, 3), "verdict": verdict})
    return ranked
