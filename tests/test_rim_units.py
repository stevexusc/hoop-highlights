"""Unit tests for the rim detector's pure math: --rim parsing, the ball-pixel
predicate from the IDEA-001 frame audit, and timeline → events post-processing."""
import pytest

from hoopclips.detectors import DetectorError
from hoopclips.detectors.rim import RimDetector, Sample, is_ball_pixel, parse_rim_spec


# --- parse_rim_spec -------------------------------------------------------------

def test_parse_rim_spec_accepts_x_y_w_h():
    assert parse_rim_spec("820,250,140,110") == (820, 250, 140, 110)


def test_parse_rim_spec_tolerates_spaces():
    assert parse_rim_spec(" 10, 20 , 30,40 ") == (10, 20, 30, 40)


@pytest.mark.parametrize("bad", [
    "oops,1,2",        # not an int
    "1,2,3",           # too few values
    "1,2,3,4,5",       # too many values
    "1,2,-3,4",        # negative width
    "1,2,3,0",         # zero height
    "-1,2,3,4",        # negative origin
    "",                # empty
])
def test_parse_rim_spec_rejects_malformed(bad):
    with pytest.raises(DetectorError, match="x,y,w,h"):
        parse_rim_spec(bad)


# --- is_ball_pixel (real-ball histogram: r 128–220, r > g > b, r − b ≥ 50) ------

@pytest.mark.parametrize("rgb,expected", [
    ((200, 100, 40), True),    # the ball orange measured in the IDEA-001 audit
    ((150, 90, 50), True),     # darker ball under the rim
    ((46, 93, 58), False),     # court green
    ((220, 220, 220), False),  # white wall/net (no r>g>b separation)
    ((204, 34, 34), False),    # red jersey (g == b, not g > b)
    ((100, 60, 20), False),    # too dark (r < 128)
    ((240, 130, 60), False),   # too bright (r > 220)
    ((180, 150, 140), False),  # washed-out skin tone (r − b < 50)
])
def test_is_ball_pixel(rgb, expected):
    assert is_ball_pixel(*rgb) is expected


# --- events_from_timeline -------------------------------------------------------

BOX_AREA = 40 * 36  # the synthetic fixture's rim box


def _samples(counts: list[int], step: float = 0.1) -> list[Sample]:
    return [Sample(t=i * step, count=c) for i, c in enumerate(counts)]


def test_flat_timeline_yields_no_events():
    detector = RimDetector()
    assert detector.events_from_timeline(_samples([0] * 50), BOX_AREA) == []


def test_one_spike_group_becomes_one_event_at_the_peak():
    detector = RimDetector()
    counts = [0] * 20 + [40, 120, 144, 90] + [0] * 20
    events = detector.events_from_timeline(_samples(counts), BOX_AREA)
    assert len(events) == 1
    assert events[0].t == pytest.approx(2.2)  # index 22, the 144-count peak
    assert events[0].source == "rim"
    assert 0.0 < events[0].confidence <= 1.0


def test_two_groups_inside_the_cooldown_merge_keeping_the_higher_peak():
    detector = RimDetector(min_gap=3.0)
    counts = [0] * 10 + [100] + [0] * 9 + [140] + [0] * 30  # peaks 1.0 s apart
    events = detector.events_from_timeline(_samples(counts), BOX_AREA)
    assert len(events) == 1
    assert events[0].t == pytest.approx(2.0)  # the 140-count peak wins


def test_two_groups_outside_the_cooldown_stay_separate():
    detector = RimDetector(min_gap=3.0)
    counts = [0] * 10 + [100] + [0] * 40 + [140] + [0] * 30  # peaks 4.1 s apart
    events = detector.events_from_timeline(_samples(counts), BOX_AREA)
    assert [round(e.t, 1) for e in events] == [1.0, 5.1]


def test_threshold_rides_on_the_median_when_the_rim_itself_reads_orange():
    # a rim region with a constant orange baseline (e.g. the painted rim) must only
    # trigger on counts well above that baseline, not on the baseline itself
    detector = RimDetector()
    baseline = [30] * 50
    assert detector.events_from_timeline(_samples(baseline), BOX_AREA) == []
    spike = [30] * 20 + [200] + [30] * 29
    events = detector.events_from_timeline(_samples(spike), BOX_AREA)
    assert len(events) == 1 and events[0].t == pytest.approx(2.0)
