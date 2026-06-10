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


@given(parsers.parse("a synthetic game video with crowd-noise bursts at {t1:g} and {t2:g} seconds"))
def given_burst_video(ctx, burst_video, t1, t2):
    ctx["video"] = burst_video
    ctx["burst_times"] = [t1, t2]


@given("a placeholder video file")
def given_placeholder_video(ctx):
    fake = ctx["tmp"] / "fake.mp4"
    fake.write_bytes(b"not really a video, existence is all that matters here")
    ctx["video"] = fake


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


# --- Given: environment ------------------------------------------------------

@given("ffmpeg is not available")
def given_no_ffmpeg(monkeypatch):
    monkeypatch.setenv("HOOPCLIPS_FFMPEG", "/nonexistent/ffmpeg")
    monkeypatch.setenv("HOOPCLIPS_FFPROBE", "/nonexistent/ffprobe")


@given("no GEMINI_API_KEY in the environment")
def given_no_gemini_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)


# --- When: CLI invocations ---------------------------------------------------

@when(parsers.parse("I run detect with the {detector:w} detector"))
def when_detect(ctx, invoke, detector):
    argv = ["detect", "--video", ctx["video"], "--detector", detector,
            "--workdir", ctx["workdir"]]
    if detector == "manual":
        argv += ["--timestamps", ctx["timestamps"]]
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


@when(parsers.parse("I run cut with {pre:g} seconds pre-roll and {post:g} seconds post-roll"))
def when_cut(ctx, invoke, pre, post):
    argv = ["cut", "--video", ctx["video"], "--workdir", ctx["workdir"],
            "--pre", pre, "--post", post]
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


@when("I run assemble")
def when_assemble(ctx, invoke):
    ctx["reel"] = ctx["tmp"] / "reel.mp4"
    argv = ["assemble", "--workdir", ctx["workdir"], "--out", ctx["reel"]]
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


@then(parsers.parse("each candidate event is within {tolerance:g} seconds of a known burst"))
def then_events_near_bursts(ctx, tolerance):
    from hoopclips.events import load_events

    events = load_events(ctx["workdir"] / "candidates.json")
    for event in events:
        nearest = min(abs(event.t - burst) for burst in ctx["burst_times"])
        assert nearest <= tolerance, (
            f"event at t={event.t:.2f}s is {nearest:.2f}s from the nearest burst "
            f"{ctx['burst_times']}"
        )


@then(parsers.parse('the output mentions "{text}"'))
def then_output_mentions(ctx, text):
    code, out, err = ctx["last"]
    assert text.lower() in (out + err).lower(), f"{text!r} not in output: {(out + err)!r}"


@then(parsers.parse('the error output mentions "{text}"'))
def then_error_mentions(ctx, text):
    code, out, err = ctx["last"]
    assert text.lower() in err.lower(), f"{text!r} not in stderr: {err!r}"
