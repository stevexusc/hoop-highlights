"""Step definitions shared across all features."""
from pathlib import Path

from pytest_bdd import given, parsers, then, when


def _record(ctx: dict, name: str, result: tuple[int, str, str]) -> None:
    ctx["results"][name] = result
    ctx["last"] = result


# --- Given: videos -----------------------------------------------------------

@given("a synthetic game video")
def given_game_video(ctx, game_video):
    ctx["video"] = game_video


@given("a placeholder video file")
def given_placeholder_video(ctx):
    fake = ctx["tmp"] / "fake.mp4"
    fake.write_bytes(b"not really a video, existence is all that matters here")
    ctx["video"] = fake


@given(parsers.parse(
    "a synthetic rim video with ball drops through the rim at {t1:g} and {t2:g} seconds"
))
def given_rim_make_video(ctx, rim_make_video, rim_fixture_spec, t1, t2):
    ctx["video"] = rim_make_video
    ctx["drop_times"] = [t1, t2]
    ctx["rim_spec"] = rim_fixture_spec


@given("a synthetic rim video where the ball never enters the rim region")
def given_rim_miss_video(ctx, rim_miss_video, rim_fixture_spec):
    ctx["video"] = rim_miss_video
    ctx["rim_spec"] = rim_fixture_spec


@given(parsers.parse("a candidates file with a rim event at {t:g} seconds"))
def given_rim_candidate(ctx, rim_make_video, t):
    from hoopclips.events import CandidateEvent, save_events

    ctx["video"] = rim_make_video
    save_events([CandidateEvent(t=t, source="rim")], ctx["workdir"] / "candidates.json")


@given("a synthetic players video with a red player and a blue player")
def given_players_video(ctx, players_video):
    ctx["video"] = players_video


@given("a synthetic players video where the red player leaves at halftime")
def given_halftime_video(ctx, halftime_video):
    ctx["video"] = halftime_video


@given("a synthetic players video with a red player and a small orange ball")
def given_ball_video(ctx, ball_video):
    ctx["video"] = ball_video


# --- Given: timestamp files --------------------------------------------------

@given(parsers.parse("a manual timestamp file listing {n:d} made baskets"))
def given_timestamps(ctx, n):
    times = [3.0, 6.0, 9.0][:n]
    path = ctx["tmp"] / "makes.csv"
    lines = ["time,note"] + [f"{t},basket {i + 1}" for i, t in enumerate(times)]
    path.write_text("\n".join(lines) + "\n")
    ctx["timestamps"] = path


@given("a manual timestamp file using mm:ss times")
def given_mmss_timestamps(ctx):
    path = ctx["tmp"] / "makes_mmss.csv"
    path.write_text("time,note\n00:03,layup\n00:06,three\n")
    ctx["timestamps"] = path


@given("a manual timestamp file with one valid time and one time past the video end")
def given_pastend_timestamps(ctx):
    path = ctx["tmp"] / "makes_pastend.csv"
    path.write_text("time,note\n3.0,real\n50.0,beyond the end\n")
    ctx["timestamps"] = path


@given("an empty manual timestamp file")
def given_empty_timestamps(ctx):
    path = ctx["tmp"] / "empty.csv"
    path.write_text("time,note\n")
    ctx["timestamps"] = path


@given(parsers.parse("a manual timestamp file with makes at {t1:g} and {t2:g} seconds"))
def given_timestamps_at(ctx, t1, t2):
    path = ctx["tmp"] / "makes_at.csv"
    path.write_text(f"time,note\n{t1},make one\n{t2},make two\n")
    ctx["timestamps"] = path


# --- Given: multi-file (phone-split) videos ----------------------------------

@given("the burst game video split into 2 sequential parts")
def given_burst_video_parts(ctx, burst_video_parts):
    ctx["videos"] = list(burst_video_parts)
    ctx["burst_times"] = [5.5, 14.5]


@given("the burst game video split into 2 parts with different resolutions")
def given_burst_video_parts_mismatched(ctx, burst_video_parts_mismatched):
    ctx["videos"] = list(burst_video_parts_mismatched)
    ctx["burst_times"] = [5.5, 14.5]


@given("a nonexistent extra part")
def given_missing_part(ctx):
    ctx["videos"] = ctx["videos"] + [ctx["tmp"] / "no_such_part.mp4"]


# --- Given: prepared pipeline state -----------------------------------------

@given(parsers.parse("cut candidate clips for {n:d} events"))
def given_cut_clips(ctx, game_video, invoke, n):
    ctx["video"] = game_video
    given_timestamps(ctx, n)
    code, _, _ = invoke(
        ["detect", "--video", ctx["video"], "--detector", "manual",
         "--timestamps", ctx["timestamps"], "--workdir", ctx["workdir"]]
    )
    assert code == 0, "precondition: detect must succeed"
    code, _, _ = invoke(
        ["cut", "--video", ctx["video"], "--workdir", ctx["workdir"],
         "--pre", "2.0", "--post", "1.0"]
    )
    assert code == 0, "precondition: cut must succeed"


@given(parsers.parse("a candidates file with {n:d} event already in the workdir"))
def given_candidates_file(ctx, n):
    from hoopclips.events import CandidateEvent, save_events

    events = [CandidateEvent(t=2.0 + i, source="stub") for i in range(n)]
    save_events(events, ctx["workdir"] / "candidates.json")


@given(parsers.parse("a candidates file with events at {t1:g} and {t2:g} seconds"))
def given_candidates_at(ctx, t1, t2):
    from hoopclips.events import CandidateEvent, save_events

    events = [CandidateEvent(t=t, source="stub") for t in (t1, t2)]
    save_events(events, ctx["workdir"] / "candidates.json")


@given("a scanned player roster")
def given_scanned_roster(ctx, invoke):
    code, out, err = invoke(
        ["players", "--video", ctx["video"], "--workdir", ctx["workdir"]]
    )
    assert code == 0, f"precondition: players scan must succeed; stderr: {err}"


@given(parsers.parse("the {color:w} player is picked"))
def given_player_picked(ctx, invoke, color):
    code, out, err = invoke(
        ["pick", "--workdir", ctx["workdir"], "--player", color]
    )
    assert code == 0, f"precondition: pick must succeed; stderr: {err}"


@given("the clips are associated with players")
def given_associated(ctx, invoke):
    code, out, err = invoke(
        ["associate", "--video", ctx["video"], "--workdir", ctx["workdir"]]
    )
    assert code == 0, f"precondition: associate must succeed; stderr: {err}"


@given("cut and confirmed clips for those candidates")
def given_cut_and_confirmed(ctx, invoke):
    code, _, err = invoke(
        ["cut", "--video", ctx["video"], "--workdir", ctx["workdir"],
         "--pre", "2.0", "--post", "1.0"]
    )
    assert code == 0, f"precondition: cut must succeed; stderr: {err}"
    code, _, err = invoke(
        ["confirm", "--workdir", ctx["workdir"], "--keep", "all", "--no-dataset"]
    )
    assert code == 0, f"precondition: confirm must succeed; stderr: {err}"


@given(parsers.parse('a ranking marking event 1 "{v1}" and event 2 "{v2}"'))
def given_ranking_file(ctx, v1, v2):
    import json

    payload = {
        "version": 1, "player": "p01", "color": "red",
        "events": [
            {"index": 1, "t": 3.0, "score": 0.4, "verdict": v1},
            {"index": 2, "t": 6.0, "score": 0.01, "verdict": v2},
            {"index": 3, "t": 9.0, "score": 0.1, "verdict": "unsure"},
        ],
    }
    (ctx["workdir"] / "ranking.json").write_text(json.dumps(payload))


# --- Given: environment ------------------------------------------------------

@given("ffmpeg is not available")
def given_no_ffmpeg(monkeypatch):
    monkeypatch.setenv("HOOPCLIPS_FFMPEG", "/nonexistent/ffmpeg")
    monkeypatch.setenv("HOOPCLIPS_FFPROBE", "/nonexistent/ffprobe")


@given("no GEMINI_API_KEY in the environment")
def given_no_gemini_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)


@given(parsers.parse("only {mb:d} MB of disk space is free"))
def given_low_disk(monkeypatch, mb):
    from hoopclips import doctor

    monkeypatch.setattr(doctor, "_free_bytes", lambda path: mb * 1024 * 1024)


# --- When: CLI invocations ---------------------------------------------------

@when(parsers.parse("I run detect with the {detector:w} detector"))
def when_detect(ctx, invoke, detector):
    argv = ["detect", "--video", ctx["video"], "--detector", detector,
            "--workdir", ctx["workdir"]]
    if detector == "manual":
        argv += ["--timestamps", ctx["timestamps"]]
    if detector == "rim" and ctx.get("rim_spec"):
        argv += ["--rim", ctx["rim_spec"]]
    _record(ctx, "detect", invoke(argv))


@when(parsers.parse('I run detect with the "{detector}" detector'))
def when_detect_quoted(ctx, invoke, detector):
    when_detect(ctx, invoke, detector)


@when("I run detect against a nonexistent video")
def when_detect_missing_video(ctx, invoke):
    missing = ctx["tmp"] / "no_such_game.mp4"
    argv = ["detect", "--video", missing, "--detector", "manual",
            "--timestamps", ctx["timestamps"], "--workdir", ctx["workdir"]]
    _record(ctx, "detect", invoke(argv))


@when("I run detect with the manual detector on all parts")
def when_detect_manual_parts(ctx, invoke):
    argv = ["detect", "--video", *ctx["videos"], "--detector", "manual",
            "--timestamps", ctx["timestamps"], "--workdir", ctx["workdir"]]
    _record(ctx, "detect", invoke(argv))


@when("I run detect on all parts")
def when_detect_parts_low_disk(ctx, invoke):
    # uses the setup-free stub detector; the merge preflight in source.resolve fires
    # before detection, so this scenario tests the disk refusal, not the detector
    argv = ["detect", "--video", *ctx["videos"], "--detector", "stub",
            "--workdir", ctx["workdir"]]
    _record(ctx, "detect", invoke(argv))


@when("I record the merged video's modification time")
def when_record_merged_mtime(ctx):
    import os

    merged = ctx["workdir"] / "merged.mp4"
    assert merged.exists(), f"no merged.mp4 in {ctx['workdir']} to record"
    ctx["merged_mtime_ns"] = os.stat(merged).st_mtime_ns


@when("I run detect with the manual detector on all parts again")
def when_detect_manual_parts_again(ctx, invoke):
    when_detect_manual_parts(ctx, invoke)


@when("I run cut on all parts with default padding")
def when_cut_parts(ctx, invoke):
    argv = ["cut", "--video", *ctx["videos"], "--workdir", ctx["workdir"]]
    _record(ctx, "cut", invoke(argv))


@when(parsers.parse("I run cut with {pre:g} seconds pre-roll and {post:g} seconds post-roll"))
def when_cut(ctx, invoke, pre, post):
    argv = ["cut", "--video", ctx["video"], "--workdir", ctx["workdir"],
            "--pre", pre, "--post", post]
    _record(ctx, "cut", invoke(argv))


@when("I run cut with default padding")
def when_cut_default(ctx, invoke):
    argv = ["cut", "--video", ctx["video"], "--workdir", ctx["workdir"]]
    _record(ctx, "cut", invoke(argv))


@when(parsers.parse("I confirm clips {first:d} and {second:d}"))
def when_confirm(ctx, invoke, first, second):
    argv = ["confirm", "--workdir", ctx["workdir"], "--keep", f"{first},{second}"]
    _record(ctx, "confirm", invoke(argv))


@when("I confirm all clips")
def when_confirm_all(ctx, invoke):
    _record(ctx, "confirm", invoke(["confirm", "--workdir", ctx["workdir"], "--keep", "all"]))


@when(parsers.parse("I confirm clips {first:d} through {last:d}"))
def when_confirm_range(ctx, invoke, first, last):
    argv = ["confirm", "--workdir", ctx["workdir"], "--keep", f"{first}-{last}"]
    _record(ctx, "confirm", invoke(argv))


@when("I run status")
def when_status(ctx, invoke):
    _record(ctx, "status", invoke(["status", "--workdir", ctx["workdir"]]))


@when("I run doctor")
def when_doctor(ctx, invoke):
    _record(ctx, "doctor", invoke(["doctor", "--workdir", ctx["workdir"]]))


@when(parsers.parse("I run detect with the manual detector from {start:g} to {end:g} seconds"))
def when_detect_manual_window(ctx, invoke, start, end):
    argv = ["detect", "--video", ctx["video"], "--detector", "manual",
            "--timestamps", ctx["timestamps"], "--workdir", ctx["workdir"],
            "--start", start, "--end", end]
    _record(ctx, "detect", invoke(argv))


@when("I run players scan")
def when_players_scan(ctx, invoke):
    argv = ["players", "--video", ctx["video"], "--workdir", ctx["workdir"]]
    _record(ctx, "players", invoke(argv))


@when(parsers.parse('I pick the "{key}" player'))
def when_pick(ctx, invoke, key):
    _record(ctx, "pick", invoke(["pick", "--workdir", ctx["workdir"], "--player", key]))


@when("I run rank")
def when_rank(ctx, invoke):
    argv = ["rank", "--video", ctx["video"], "--workdir", ctx["workdir"]]
    _record(ctx, "rank", invoke(argv))


@when("I run review")
def when_review(ctx, invoke):
    _record(ctx, "review", invoke(["review", "--workdir", ctx["workdir"]]))


@when("I run assemble")
def when_assemble(ctx, invoke):
    ctx["reel"] = ctx["tmp"] / "reel.mp4"
    argv = ["assemble", "--workdir", ctx["workdir"], "--out", ctx["reel"]]
    _record(ctx, "assemble", invoke(argv))


@when("I associate clips with players")
def when_associate(ctx, invoke):
    argv = ["associate", "--video", ctx["video"], "--workdir", ctx["workdir"]]
    _record(ctx, "associate", invoke(argv))


@when(parsers.parse('I assemble the reel for player "{key}"'))
def when_assemble_player(ctx, invoke, key):
    reel = ctx["tmp"] / f"reel_{key}.mp4"
    ctx.setdefault("reels", {})[key] = reel
    argv = ["assemble", "--workdir", ctx["workdir"], "--out", reel, "--player", key]
    _record(ctx, "assemble", invoke(argv))


@when("I assemble the reel for everyone")
def when_assemble_everyone(ctx, invoke):
    reel = ctx["tmp"] / "reel_everyone.mp4"
    ctx.setdefault("reels", {})["everyone"] = reel
    argv = ["assemble", "--workdir", ctx["workdir"], "--out", reel]
    _record(ctx, "assemble", invoke(argv))


# --- Then: outcomes ----------------------------------------------------------

@then(parsers.parse("the {command:w} command succeeds"))
def then_succeeds(ctx, command):
    code, out, err = ctx["results"][command]
    assert code == 0, f"{command} exited {code}; stderr: {err}"


@then(parsers.parse("the {command:w} command fails with exit code {expected:d}"))
def then_fails(ctx, command, expected):
    code, out, err = ctx["results"][command]
    assert code == expected, f"{command} exited {code} (wanted {expected}); stderr: {err}"


@then(parsers.parse("the candidates file contains {n:d} events"))
def then_candidates_count(ctx, n):
    from hoopclips.events import load_events

    events = load_events(ctx["workdir"] / "candidates.json")
    assert len(events) == n, f"expected {n} events, got {len(events)}"


@then(parsers.parse("the review folder contains {n:d} clips"))
def then_review_count(ctx, n):
    clips = sorted((ctx["workdir"] / "review").glob("*.mp4"))
    assert len(clips) == n, f"expected {n} review clips, found {[c.name for c in clips]}"


@then(parsers.parse("the confirmed folder contains {n:d} clips"))
def then_confirmed_count(ctx, n):
    clips = sorted((ctx["workdir"] / "confirmed").glob("*.mp4"))
    assert len(clips) == n, f"expected {n} confirmed clips, found {[c.name for c in clips]}"


@then(parsers.parse("each review clip is about {expected:g} seconds long"))
def then_clip_durations(ctx, expected):
    from hoopclips.ffmpeg import probe_duration

    clips = sorted((ctx["workdir"] / "review").glob("*.mp4"))
    assert clips, "no review clips found"
    for clip in clips:
        dur = probe_duration(clip)
        assert abs(dur - expected) < 0.6, f"{clip.name}: duration {dur:.2f}s, wanted ~{expected}s"


@then(parsers.parse("review clip {idx:d} is about {expected:g} seconds long"))
def then_clip_duration_at(ctx, idx, expected):
    from hoopclips.ffmpeg import probe_duration

    clips = sorted((ctx["workdir"] / "review").glob("clip_*.mp4"))
    by_index = {int(p.name.split("_")[1]): p for p in clips}
    assert idx in by_index, f"no review clip with index {idx}: {sorted(by_index)}"
    dur = probe_duration(by_index[idx])
    assert abs(dur - expected) < 0.6, f"clip {idx}: duration {dur:.2f}s, wanted ~{expected}s"


@then(parsers.parse("review clip {idx:d} was cut with {pre:g} s pre-roll and {post:g} s post-roll"))
def then_clip_padding_at(ctx, idx, pre, post):
    """Assert the per-source padding recorded in clips.json for one clip (IDEA-026)."""
    import json

    clips = json.loads((ctx["workdir"] / "clips.json").read_text())["clips"]
    by_index = {entry["index"]: entry for entry in clips}
    assert idx in by_index, f"no clips.json entry with index {idx}: {sorted(by_index)}"
    entry = by_index[idx]
    assert (entry["pre"], entry["post"]) == (pre, post), (
        f"clip {idx}: padding {entry['pre']}/{entry['post']}, wanted {pre}/{post}"
    )


@then("the output warns about a skipped event")
def then_warns_skipped(ctx):
    code, out, err = ctx["results"]["cut"]
    combined = (out + err).lower()
    assert "skip" in combined, f"no skip warning in output: {combined!r}"


@then("the reel file exists")
def then_reel_exists(ctx):
    assert ctx["reel"].exists() and ctx["reel"].stat().st_size > 0


@then("the reel is about as long as the confirmed clips combined")
def then_reel_duration(ctx):
    from hoopclips.ffmpeg import probe_duration

    clips = sorted((ctx["workdir"] / "confirmed").glob("*.mp4"))
    expected = sum(probe_duration(c) for c in clips)
    actual = probe_duration(ctx["reel"])
    assert abs(actual - expected) < 1.0, f"reel {actual:.2f}s vs clips total {expected:.2f}s"


@then(parsers.parse('the output mentions "{text}"'))
def then_output_mentions(ctx, text):
    code, out, err = ctx["last"]
    assert text.lower() in (out + err).lower(), f"{text!r} not in output: {(out + err)!r}"


def _load_roster(ctx) -> dict:
    import json

    path = ctx["workdir"] / "players.json"
    assert path.exists(), f"no players.json in {ctx['workdir']}"
    return json.loads(path.read_text())


@then(parsers.parse("the roster lists {n:d} players"))
def then_roster_count(ctx, n):
    roster = _load_roster(ctx)
    found = [(p["id"], p["color"]) for p in roster["players"]]
    assert len(found) == n, f"expected {n} roster players, got {found}"


@then(parsers.parse("each roster player has at least {n:d} thumbnail"))
def then_roster_thumbnails(ctx, n):
    roster = _load_roster(ctx)
    for player in roster["players"]:
        thumbs = [ctx["workdir"] / t for t in player["thumbnails"]]
        existing = [t for t in thumbs if t.exists() and t.stat().st_size > 0]
        assert len(existing) >= n, (
            f"player {player['id']} ({player['color']}) has {len(existing)} "
            f"thumbnails, wanted >= {n}"
        )


@then(parsers.parse('the roster selection is "{color}"'))
def then_roster_selection(ctx, color):
    roster = _load_roster(ctx)
    selected = roster.get("selected")
    assert selected, "no player selected in players.json"
    by_id = {p["id"]: p for p in roster["players"]}
    assert by_id[selected]["color"] == color, (
        f"selected {selected} is {by_id[selected]['color']!r}, wanted {color!r}"
    )


def _clip_players(ctx) -> dict:
    import json

    path = ctx["workdir"] / "clip_players.json"
    assert path.exists(), f"no clip_players.json in {ctx['workdir']}"
    return json.loads(path.read_text())


@then(parsers.parse('clip {idx:d} is associated with the "{color}" player'))
def then_clip_associated(ctx, idx, color):
    data = _clip_players(ctx)
    by_index = {c["index"]: c for c in data["clips"]}
    assert idx in by_index, f"no associated clip with index {idx}: {sorted(by_index)}"
    color_ids = {p["id"] for p in data["roster"] if p["color"] == color}
    present = set(by_index[idx].get("players") or [])
    assert present & color_ids, (
        f"clip {idx} present={present} not associated with {color!r} "
        f"(ids {color_ids}); shares={by_index[idx]['color_shares']}"
    )


@then(parsers.parse('clip {idx:d} is not associated with the "{color}" player'))
def then_clip_not_associated(ctx, idx, color):
    data = _clip_players(ctx)
    by_index = {c["index"]: c for c in data["clips"]}
    assert idx in by_index, f"no associated clip with index {idx}: {sorted(by_index)}"
    color_ids = {p["id"] for p in data["roster"] if p["color"] == color}
    present = set(by_index[idx].get("players") or [])
    assert not (present & color_ids), (
        f"clip {idx} unexpectedly associated with {color!r}; "
        f"shares={by_index[idx]['color_shares']}"
    )


@then(parsers.parse('the reel for "{key}" contains {n:d} clip'))
def then_reel_clip_count(ctx, key, n):
    from hoopclips.ffmpeg import probe_duration

    reel = ctx["reels"][key]
    assert reel.exists() and reel.stat().st_size > 0, f"reel {reel} missing"
    confirmed = sorted((ctx["workdir"] / "confirmed").glob("clip_*.mp4"))
    assert confirmed, "no confirmed clips to size against"
    # clips were cut with pre=2/post=1 → ~3 s each; count by total reel duration
    per_clip = probe_duration(confirmed[0])
    reel_dur = probe_duration(reel)
    found = round(reel_dur / per_clip)
    assert found == n, (
        f"reel for {key!r} is {reel_dur:.2f}s (~{found} clips of {per_clip:.2f}s), "
        f"wanted {n}"
    )


@then(parsers.parse('the ranking marks event {idx:d} as "{verdict}"'))
def then_ranking_verdict(ctx, idx, verdict):
    import json

    path = ctx["workdir"] / "ranking.json"
    assert path.exists(), f"no ranking.json in {ctx['workdir']}"
    ranking = json.loads(path.read_text())
    by_index = {entry["index"]: entry for entry in ranking["events"]}
    assert idx in by_index, f"no ranked event with index {idx}: {sorted(by_index)}"
    actual = by_index[idx]["verdict"]
    assert actual == verdict, (
        f"event {idx} verdict {actual!r} (score {by_index[idx]['score']}), wanted {verdict!r}"
    )


@then(parsers.parse('the error output mentions "{text}"'))
def then_error_mentions(ctx, text):
    code, out, err = ctx["last"]
    assert text.lower() in err.lower(), f"{text!r} not in stderr: {err!r}"


def _review_page(ctx) -> str:
    path = ctx["workdir"] / "review.html"
    assert path.exists(), f"no review.html in {ctx['workdir']}"
    return path.read_text()


@then("the review page exists")
def then_review_page_exists(ctx):
    _review_page(ctx)


@then(parsers.parse("the review page references {n:d} clips"))
def then_review_page_clip_count(ctx, n):
    page = _review_page(ctx)
    clips = sorted((ctx["workdir"] / "review").glob("clip_*.mp4"))
    assert len(clips) == n, f"precondition: expected {n} review clips, found {len(clips)}"
    missing = [c.name for c in clips if c.name not in page]
    assert not missing, f"clips not referenced on the review page: {missing}"


@then(parsers.parse('the review page mentions "{text}"'))
def then_review_page_mentions(ctx, text):
    page = _review_page(ctx)
    assert text.lower() in page.lower(), f"{text!r} not on the review page"


@then("the review page contains the suggested keep command")
def then_review_page_keep_command(ctx):
    page = _review_page(ctx)
    assert "--keep" in page, "no suggested confirm --keep command on the review page"


def _roster_entry(ctx, color: str) -> dict:
    roster = _load_roster(ctx)
    entry = next((p for p in roster["players"] if p["color"] == color), None)
    assert entry, f"no {color!r} roster entry: {[p['color'] for p in roster['players']]}"
    return entry


@then(parsers.parse('the "{color}" roster entry has a ball hint'))
def then_roster_ball_hint(ctx, color):
    entry = _roster_entry(ctx, color)
    hint = entry.get("hint") or ""
    assert "ball" in hint.lower(), f"{color} entry has no ball hint: {entry}"


@then(parsers.parse('the "{color}" roster entry has no ball hint'))
def then_roster_no_ball_hint(ctx, color):
    entry = _roster_entry(ctx, color)
    assert not entry.get("hint"), f"{color} entry unexpectedly hinted: {entry['hint']!r}"


# --- Then: multi-file (phone-split) ------------------------------------------

@then(parsers.parse("each candidate event is within {tolerance:g} seconds of a known burst"))
def then_events_near_bursts(ctx, tolerance):
    import json as _json

    path = ctx["workdir"] / "candidates.json"
    assert path.exists(), f"no candidates.json in {ctx['workdir']}"
    candidates = _json.loads(path.read_text())
    events = candidates if isinstance(candidates, list) else candidates.get("events", [])
    for event in events:
        t = event["t"] if isinstance(event, dict) else event.t
        nearest = min(abs(t - burst) for burst in ctx["burst_times"])
        assert nearest <= tolerance, (
            f"event at t={t:.2f}s is {nearest:.2f}s from the nearest burst "
            f"{ctx['burst_times']}"
        )


@then("the merged video's modification time is unchanged")
def then_merged_mtime_unchanged(ctx):
    import os

    assert "merged_mtime_ns" in ctx, "merged mtime was never recorded"
    merged = ctx["workdir"] / "merged.mp4"
    assert merged.exists(), f"no merged.mp4 in {ctx['workdir']}"
    after = os.stat(merged).st_mtime_ns
    assert after == ctx["merged_mtime_ns"], (
        f"merged.mp4 was rewritten on re-run: mtime {ctx['merged_mtime_ns']} -> {after}"
    )


@then(parsers.parse('the merge manifest records mode "{mode}"'))
def then_merge_manifest_mode(ctx, mode):
    import json as _json

    manifest_path = ctx["workdir"] / "merged.json"
    assert manifest_path.exists(), f"no merged.json in {ctx['workdir']}"
    manifest = _json.loads(manifest_path.read_text())
    assert manifest.get("mode") == mode, (
        f"merge manifest mode {manifest.get('mode')!r}, wanted {mode!r}"
    )
    assert (ctx["workdir"] / "merged.mp4").exists(), "no merged.mp4 in the workdir"
