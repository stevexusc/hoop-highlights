"""Unit tests for the classical orange-ball make/non_make verify pass (IDEA-035).

The shipped classifier is a hardcoded logistic over 4 pooled orange-pixel features
(below_max, below_mean, low_max, rim_max) extracted from the rim ROI over a window
centred on the make moment (rim spike + ~0.9 s). These tests pin the pure feature
math, the band geometry, the logistic decision at the class means, and the detector
wiring (off by default; re-scores when opted in; never crashes a run).
"""
import pytest

from hoopclips.detectors import classical_make
from hoopclips.detectors.classical_make import (
    frame_signal,
    make_probability,
    pool_features,
    verify_events,
)
from hoopclips.detectors.rim import RimDetector, parse_rim_spec
from hoopclips.events import CandidateEvent
from hoopclips import ffmpeg


# A color inside the IDEA-001 ball histogram (r 128–220, r > g > b, r − b ≥ 50).
BALL = (200, 100, 40)
GREEN = (46, 93, 58)     # court — not a ball pixel
WHITE = (220, 220, 220)  # net — not a ball pixel


def _rgb_frame(width: int, height: int, fill, blocks) -> bytes:
    """Raw RGB bytes for a width×height frame filled with `fill`, then each
    (x0, y0, x1, y1, color) block painted on top (half-open ranges)."""
    pixels = bytearray()
    for _ in range(width * height):
        pixels.extend(fill)
    for x0, y0, x1, y1, color in blocks:
        for yy in range(y0, y1):
            for xx in range(x0, x1):
                off = (yy * width + xx) * 3
                pixels[off:off + 3] = bytes(color)
    return bytes(pixels)


# --- frame_signal (pure PPM-byte math + band split) -----------------------------

def test_frame_signal_splits_rim_and_below_bands():
    # 10×10 ROI: rim line at int(10*0.45)=4. Orange block y 5–8 (below), 3 wide.
    raw = _rgb_frame(10, 10, GREEN, [(2, 5, 5, 8, BALL)])
    rim_c, below_c, low = frame_signal(10, 10, raw)
    assert rim_c == 0
    assert below_c == 9               # 3 wide × 3 tall, all below the rim line (y>=4)
    assert low == pytest.approx(7 / 9)  # lowest orange row is y=7, /(height-1)=9


def test_frame_signal_counts_rim_band_above_the_line():
    # orange above the rim line (y 1–3) → rim band, none below
    raw = _rgb_frame(10, 10, GREEN, [(0, 1, 4, 3, BALL)])
    rim_c, below_c, low = frame_signal(10, 10, raw)
    assert rim_c == 8        # 4 wide × 2 tall
    assert below_c == 0
    assert low == pytest.approx(2 / 9)  # lowest orange row is y=2


def test_frame_signal_no_ball_is_all_zero():
    raw = _rgb_frame(10, 10, GREEN, [(0, 0, 10, 10, WHITE)])
    assert frame_signal(10, 10, raw) == (0, 0, 0.0)


# --- pool_features (pure pooling over the window) -------------------------------

def test_pool_features_pools_max_and_mean():
    per_frame = [(10, 4, 0.3), (20, 8, 0.7), (0, 0, 0.5)]
    f = pool_features(per_frame)
    assert f["below_max"] == 8.0
    assert f["below_mean"] == pytest.approx((4 + 8 + 0) / 3)
    assert f["low_max"] == pytest.approx(0.7)
    assert f["rim_max"] == 20.0


def test_pool_features_empty_window_is_all_zero():
    assert pool_features([]) == {
        "below_max": 0.0, "below_mean": 0.0, "low_max": 0.0, "rim_max": 0.0,
    }


# --- make_probability (the hardcoded logistic) ----------------------------------

def test_make_probability_at_train_class_means_separates():
    # Train-set class means on the rim-spike base (module docstring). The make-mean must
    # score higher than the non_make-mean — the learned separation, modest but consistent.
    make_mean = {"below_max": 514.6, "below_mean": 82.24, "low_max": 0.81, "rim_max": 151.8}
    non_make_mean = {"below_max": 273.52, "below_mean": 55.04, "low_max": 0.67, "rim_max": 261.1}
    p_make = make_probability(make_mean)
    p_non = make_probability(non_make_mean)
    assert p_make >= classical_make.MAKE_THRESHOLD
    assert p_non < classical_make.MAKE_THRESHOLD
    assert p_make > p_non


def test_make_probability_is_a_probability():
    for feats in (
        {"below_max": 0.0, "below_mean": 0.0, "low_max": 0.0, "rim_max": 0.0},
        {"below_max": 999.0, "below_mean": 500.0, "low_max": 1.0, "rim_max": 999.0},
    ):
        p = make_probability(feats)
        assert 0.0 <= p <= 1.0


def test_make_probability_make_like_signature_scores_higher_than_clank():
    # The dominant stable cue at the rim-spike base is rim_max: a make leaves LESS orange
    # clutter in the rim band than a clank that keeps rattling. Hold the other features
    # equal and vary only rim_max — less clutter must score more make-like.
    base = {"below_max": 400.0, "below_mean": 70.0, "low_max": 0.78}
    p_make_like = make_probability({**base, "rim_max": 152.0})   # clean: little rim clutter
    p_clank_like = make_probability({**base, "rim_max": 261.0})  # clank: more rim clutter
    assert p_make_like > p_clank_like


# --- verify_events (ffmpeg-driven, over the rim fixture) ------------------------

def test_verify_events_rescores_and_keeps_all(rim_make_video, rim_fixture_spec):
    """The pass NEVER drops events — it re-scores confidence + note. Every input event
    comes back out (recall-safe), tagged with a classical make/non_make note."""
    box = parse_rim_spec(rim_fixture_spec)
    duration = ffmpeg.probe_duration(rim_make_video)
    dims = ffmpeg.probe_dimensions(rim_make_video)
    events = [CandidateEvent(t=6.2, source="rim", note="ball at rim"),
              CandidateEvent(t=15.2, source="rim", note="ball at rim")]
    out = verify_events(rim_make_video, events, box, duration, dims)
    assert len(out) == len(events)
    assert all("classical" in e.note for e in out)
    assert all(("make p=" in e.note) or ("non_make p=" in e.note) for e in out)


def test_verify_events_keeps_event_past_end_of_video(rim_make_video, rim_fixture_spec):
    """An event past the end yields no frames → all-zero features → scored, never crashed,
    and the event is still returned (recall-safe)."""
    box = parse_rim_spec(rim_fixture_spec)
    duration = ffmpeg.probe_duration(rim_make_video)
    dims = ffmpeg.probe_dimensions(rim_make_video)
    event = CandidateEvent(t=duration + 50.0, source="rim")
    out = verify_events(rim_make_video, [event], box, duration, dims)
    assert len(out) == 1
    assert out[0].t == event.t


# --- RimDetector wiring: classical pass is OFF by default -----------------------

def test_rim_detector_classical_off_by_default(rim_make_video, rim_fixture_spec, monkeypatch):
    """The classical pass must NOT run unless explicitly opted in — no event should gain
    a [classical …] note when the option is absent."""
    def _boom(*args, **kwargs):
        raise AssertionError("classical_make.verify_events must not run unless opted in")

    monkeypatch.setattr(classical_make, "verify_events", _boom)
    events = RimDetector().detect(rim_make_video, rim=rim_fixture_spec, verify=False)
    assert events
    assert all("classical" not in e.note for e in events)


def test_rim_detector_classical_opt_in_rescore(rim_make_video, rim_fixture_spec):
    """With classical=True the detector re-scores every candidate (keeps them all)."""
    events = RimDetector().detect(
        rim_make_video, rim=rim_fixture_spec, verify=False, classical=True,
    )
    assert events
    assert all("classical" in e.note for e in events)
