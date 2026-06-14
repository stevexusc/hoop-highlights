"""Unit tests for the pass-through trajectory filter's pure math + one ffmpeg-driven
integration over the rim fixture.

The discriminator (30-candidate label audit, WORKLOG 2026-06-13): a made basket keeps
descending through the net, so the ball appears BELOW the rim line for several frames;
a rim clank deflects up/away, so it rarely does. These tests pin the below-rim count,
the pass-through predicate, the analysis-box geometry, and that a real make survives.
"""
import pytest

from hoopclips import ffmpeg
from hoopclips.detectors.passthrough import (
    analysis_box,
    below_rim_count,
    filter_candidates,
    passes_through,
)
from hoopclips.detectors.rim import RimDetector, parse_rim_spec
from hoopclips.events import CandidateEvent


# --- below_rim_count (pure PPM-byte math) ---------------------------------------

# A color inside the IDEA-001 ball histogram (r 128–220, r > g > b, r − b ≥ 50).
BALL = (200, 100, 40)
GREEN = (46, 93, 58)   # court — not a ball pixel
WHITE = (220, 220, 220)  # net/wall — not a ball pixel


def _rgb_frame(width: int, height: int, fill, blocks) -> bytes:
    """Build raw RGB bytes for a width×height frame filled with `fill`, then paint
    each (x0, y0, x1, y1, color) block (half-open ranges) on top."""
    pixels = bytearray()
    for _ in range(width * height):
        pixels.extend(fill)
    for x0, y0, x1, y1, color in blocks:
        for yy in range(y0, y1):
            for xx in range(x0, x1):
                off = (yy * width + xx) * 3
                pixels[off:off + 3] = bytes(color)
    return bytes(pixels)


def test_below_rim_count_counts_only_orange_below_the_line():
    # 10×10 frame, rim-bottom line at local y=5; a 3×3 orange block at y 6–9 (below)
    raw = _rgb_frame(10, 10, GREEN, [(2, 6, 5, 9, BALL)])
    assert below_rim_count(10, 10, raw, rim_bottom_local=5) == 9


def test_below_rim_count_ignores_orange_above_the_line():
    # same orange block but placed ABOVE the rim-bottom line (y 1–4)
    raw = _rgb_frame(10, 10, GREEN, [(2, 1, 5, 4, BALL)])
    assert below_rim_count(10, 10, raw, rim_bottom_local=5) == 0


def test_below_rim_count_ignores_non_ball_colors_below_the_line():
    # white net + green court below the line are not ball pixels
    raw = _rgb_frame(10, 10, GREEN, [(0, 6, 10, 10, WHITE)])
    assert below_rim_count(10, 10, raw, rim_bottom_local=5) == 0


def test_below_rim_count_line_is_strict_greater_than():
    # a row exactly ON the line (local y == rim_bottom_local) is NOT below it
    raw = _rgb_frame(10, 10, GREEN, [(0, 5, 10, 6, BALL)])
    assert below_rim_count(10, 10, raw, rim_bottom_local=5) == 0
    # the row just under the line IS below
    raw_under = _rgb_frame(10, 10, GREEN, [(0, 6, 10, 7, BALL)])
    assert below_rim_count(10, 10, raw_under, rim_bottom_local=5) == 10


# --- passes_through (pure predicate over per-frame below counts) ----------------

def test_passes_through_true_when_enough_frames_are_below():
    assert passes_through([0, 0, 9, 9, 10], min_below_frames=2, below_px=8) is True


def test_passes_through_false_when_too_few_frames_reach_threshold():
    assert passes_through([0, 1, 2, 0], min_below_frames=2, below_px=8) is False


def test_passes_through_false_on_all_zero_below_counts():
    # a clank that never goes below the rim
    assert passes_through([0, 0, 0]) is False


def test_passes_through_exactly_min_below_frames_at_exactly_below_px():
    # exactly 2 frames at exactly the 8-px floor → True (boundary inclusive)
    assert passes_through([8, 8], min_below_frames=2, below_px=8) is True


def test_passes_through_one_short_of_min_below_frames():
    assert passes_through([8, 7], min_below_frames=2, below_px=8) is False


def test_passes_through_just_under_below_px_does_not_count():
    assert passes_through([7, 7, 7], min_below_frames=2, below_px=8) is False


# --- analysis_box (pure geometry) -----------------------------------------------

def test_analysis_box_widens_keeps_top_extends_down_clamped():
    box = analysis_box((150, 70, 40, 36), (320, 240))
    x, y, w, h = box
    # top is kept at the rim top
    assert y == 70
    # x widened ~30px each side (150-30=120), clamped to >= 0
    assert x == 120
    # width widened by ~30 each side: 40 + 60 = 100, x+w within frame
    assert w == 100
    assert x + w <= 320
    # height extended DOWN by max(110, 2*36)=110 from rim top; clamped within 240
    # rim_top y=70, so 70 + 36 + 110 = 216 <= 240 → h = 36 + 110 = 146
    assert h == 146
    assert y + h <= 240
    # the rim-bottom line within the box is at local y = original h (36)


def test_analysis_box_clamps_x_to_left_edge():
    # rim near the left edge: widening would go negative → clamp to 0
    x, y, w, h = analysis_box((10, 70, 40, 36), (320, 240))
    assert x == 0


def test_analysis_box_clamps_height_to_frame_bottom():
    # rim low in the frame: extending down 110 would exceed 240 → clamp
    x, y, w, h = analysis_box((150, 180, 40, 36), (320, 240))
    assert y == 180
    assert y + h <= 240
    assert h == 240 - 180  # clamped flush to the bottom


# --- filter_candidates (ffmpeg-driven, over the rim_make_video fixture) ---------

def test_filter_candidates_keeps_a_make_whose_ball_goes_below_the_rim(
    rim_make_video, rim_fixture_spec
):
    box = parse_rim_spec(rim_fixture_spec)
    duration = ffmpeg.probe_duration(rim_make_video)
    dims = ffmpeg.probe_dimensions(rim_make_video)
    # the fixture's first drop: the ball descends through the rim around 6.2 s
    event = CandidateEvent(t=6.2, source="rim", note="ball at rim — 80 orange px")
    kept = filter_candidates(rim_make_video, [event], box, duration, dims)
    assert len(kept) == 1
    assert kept[0].t == pytest.approx(6.2)
    assert "pass-through" in kept[0].note


def test_filter_candidates_keeps_on_extraction_failure(rim_make_video, rim_fixture_spec):
    # recall safety: an event past the end of the video yields no frames; KEEP it
    box = parse_rim_spec(rim_fixture_spec)
    duration = ffmpeg.probe_duration(rim_make_video)
    dims = ffmpeg.probe_dimensions(rim_make_video)
    event = CandidateEvent(t=duration + 50.0, source="rim")
    kept = filter_candidates(rim_make_video, [event], box, duration, dims)
    assert len(kept) == 1
    assert kept[0].t == event.t


# --- RimDetector integration: passthrough=False disables the filter -------------

def test_rim_detector_passthrough_false_skips_the_filter(
    rim_make_video, rim_fixture_spec, monkeypatch
):
    """With passthrough=False the detector must NOT call the filter — the events from
    events_from_timeline pass through unchanged (none gain a [pass-through] note)."""
    import hoopclips.detectors.passthrough as passthrough_mod

    def _boom(*args, **kwargs):  # the filter must never run when disabled
        raise AssertionError("filter_candidates must not be called when passthrough=False")

    monkeypatch.setattr(passthrough_mod, "filter_candidates", _boom)
    events = RimDetector().detect(
        rim_make_video, rim=rim_fixture_spec, verify=False, passthrough=False,
    )
    assert events  # the two synthetic makes are still found
    assert all("pass-through" not in e.note for e in events)


def test_rim_detector_passthrough_default_keeps_the_synthetic_makes(
    rim_make_video, rim_fixture_spec
):
    """Recall safety net at the detector level: the default-on pass-through filter must
    NOT drop the fixture's legitimate makes (their ball goes below the rim)."""
    events = RimDetector().detect(rim_make_video, rim=rim_fixture_spec, verify=False)
    assert len(events) == 2
    assert all("pass-through" in e.note for e in events)
