"""Rim detector scenarios — orange-pixel rim scan as a first-class detector.

The shared conftest provides the rim fixtures (given steps) and routes the generic
"I run detect with the rim detector" step through --rim; this module adds the
rim-specific invocations and assertions.
"""
from pytest_bdd import parsers, scenarios, then, when

scenarios("rim_detector.feature")


def _record(ctx: dict, name: str, result: tuple[int, str, str]) -> None:
    ctx["results"][name] = result
    ctx["last"] = result


# --- When ----------------------------------------------------------------------

@when(parsers.parse('I run detect with the rim detector and rim region "{spec}"'))
def when_detect_rim_region(ctx, invoke, spec):
    argv = ["detect", "--video", ctx["video"], "--detector", "rim",
            "--workdir", ctx["workdir"], "--rim", spec]
    _record(ctx, "detect", invoke(argv))


@when(parsers.parse("I run detect with the rim detector in {seg:g} second segments"))
def when_detect_rim_segmented(ctx, invoke, seg):
    argv = ["detect", "--video", ctx["video"], "--detector", "rim",
            "--workdir", ctx["workdir"], "--rim", ctx["rim_spec"],
            "--segment-seconds", seg]
    _record(ctx, "detect", invoke(argv))


@when(parsers.parse("I run detect with the rim detector in {seg:g} second segments again"))
def when_detect_rim_segmented_again(ctx, invoke, seg):
    when_detect_rim_segmented(ctx, invoke, seg)


@when(parsers.parse("I run detect with the rim detector from {start:g} to {end:g} seconds"))
def when_detect_rim_window(ctx, invoke, start, end):
    argv = ["detect", "--video", ctx["video"], "--detector", "rim",
            "--workdir", ctx["workdir"], "--rim", ctx["rim_spec"],
            "--start", start, "--end", end]
    _record(ctx, "detect", invoke(argv))


# --- Then ----------------------------------------------------------------------

@then(parsers.parse("each candidate event is within {tolerance:g} seconds of a known drop"))
def then_events_near_drops(ctx, tolerance):
    from hoopclips.events import load_events

    events = load_events(ctx["workdir"] / "candidates.json")
    for event in events:
        nearest = min(abs(event.t - drop) for drop in ctx["drop_times"])
        assert nearest <= tolerance, (
            f"event at t={event.t:.2f}s is {nearest:.2f}s from the nearest drop "
            f"{ctx['drop_times']}"
        )
