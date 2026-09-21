import pytest

from hoopclips.calibration import CalibrationSchedule


def row(t=0):
    return {'at_s': t, 'box': [20, 20, 100, 80], 'opening': [40, 90, 50]}


def test_static_and_checkpoint_boundaries():
    old = row()
    new = {'at_s': 60, 'box': [30, 30, 100, 80], 'opening': [50, 100, 60]}
    schedule = CalibrationSchedule({'checkpoints': [old, new]}, (1920, 1080))
    assert schedule(59.999) == (tuple(old['box']), tuple(old['opening']))
    assert schedule(60) == schedule(480) == (tuple(new['box']), tuple(new['opening']))
    assert CalibrationSchedule(old, (1920, 1080))(100) == schedule(0)
    new['box'][0] = 99
    assert schedule(60)[0][0] == 30


@pytest.mark.parametrize('rows', [[], [row(1)], [row(), row()], [row(), row(-1)],
                                 [row(), row(float('nan'))], [row(), row(True)]])
def test_invalid_checkpoints(rows):
    with pytest.raises(ValueError):
        CalibrationSchedule({'checkpoints': rows}, (1920, 1080))


@pytest.mark.parametrize('patch', [
    {'box': [-1, 20, 100, 80]}, {'box': [20, 20, 0, 80]},
    {'box': [20, 20, 2000, 80]}, {'box': [20., 20, 100, 80]},
    {'opening': [90, 40, 50]}, {'opening': [40, 90, float('nan')]},
    {'opening': [40, 90, 200]}, {'opening': [0, 90, 50]}])
def test_invalid_geometry(patch):
    with pytest.raises(ValueError):
        CalibrationSchedule({**row(), **patch}, (1920, 1080))


@pytest.mark.parametrize('t', [-1, float('inf'), float('nan')])
def test_invalid_query_time(t):
    with pytest.raises(ValueError):
        CalibrationSchedule(row(), (1920, 1080))(t)


def test_dynamic_geometry_bypasses_cache_and_preserves_crossing_ownership(monkeypatch):
    from hoopclips.detectors import passthrough as module
    from hoopclips.events import CandidateEvent
    from pathlib import Path
    events = [CandidateEvent(t=59.8, proposal_id='a'), CandidateEvent(t=60.1, proposal_id='b')]
    schedule = CalibrationSchedule({'checkpoints': [row(),
        {'at_s': 60, 'box': [30, 30, 100, 80], 'opening': [50, 100, 60]}]}, (200, 200))
    monkeypatch.setattr(module.ffmpeg, 'ffmpeg_path', lambda: 'fake')
    boxes = []
    def frames(binary, video, t, box, duration, **kwargs):
        boxes.append(box)
        return 4, 4, [b'']
    monkeypatch.setattr(module, '_frames_for_event', frames)
    # The early event sees a crossing nearer the later event across the checkpoint.
    calls = []
    def crossing(*args, **kwargs):
        calls.append(args[3:6])
        return ([module.BallTrajectory(frames=4, crossing_x=60, confidence=.9,
                                       crossing_frame=10.5 if len(calls) == 1 else 6)], 1)
    monkeypatch.setattr(module, 'crossing_evidence', crossing)
    diagnostics = []
    result = module.filter_candidates(Path('fake'), events, tuple(row()['box']), 100, (200, 200),
        opening=tuple(row()['opening']), geometry_at=schedule,
        cached_records={'a': {'included': False}, 'b': {'included': False}},
        diagnostics_cb=diagnostics.append)
    assert len(result) == 2
    assert diagnostics[0]['reason'] == 'crossing_owned_by_nearer_proposal'
    assert result[0].verification_status == 'uncertain'
    assert result[1].verification_status == 'verified_make'
    assert boxes[0] != boxes[1]
    assert [d['opening'] for d in diagnostics] == [schedule(59.8)[1], schedule(60.1)[1]]


def test_private_0920_crossing_recovery():
    """AI-inspected development regression, not human ground truth or held-out recall."""
    import json
    from pathlib import Path
    from hoopclips import ffmpeg
    from hoopclips.detectors.passthrough import filter_candidates
    from hoopclips.events import CandidateEvent
    root = Path(__file__).resolve().parents[1] / 'dataset/clip_examples/2026-09-20-my-movie'
    if not (root/'examples.json').exists():
        pytest.skip('private September 20 media manifest absent')
    source = next(s for s in json.loads((root/'examples.json').read_text())['sources']
                  if s['id'] == '8743598462c7300bf25cc1ae')
    video = Path(source['path'])
    if not video.exists():
        pytest.skip('private September 20 media absent')
    assert video.stat().st_size == source['size_bytes']
    dims = ffmpeg.probe_dimensions(video)
    schedule = CalibrationSchedule({'checkpoints': [
        {'at_s': 0, 'box': [780,392,112,98], 'opening': [808,860,436]},
        {'at_s': 60, 'box': [812,430,112,98], 'opening': [840,890,474]}]}, dims)
    box, opening = schedule(0)
    events = [CandidateEvent(t=t, source='rim') for t in [178.9, 185.8]]
    result = filter_candidates(video, events, box, ffmpeg.probe_duration(video), dims,
                               opening=opening, geometry_at=schedule)
    assert len(result) == 2
    assert result[0].verification_status == 'uncertain'
    assert result[1].verification_status == 'verified_make'
    assert result[1].crossing_t == pytest.approx(186.05, abs=.15)
    assert all(not event.player for event in result)
