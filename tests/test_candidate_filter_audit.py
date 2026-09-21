import importlib.util
import json
from pathlib import Path
import sys
from dataclasses import replace


spec = importlib.util.spec_from_file_location('evaluate_candidate_filter', Path(__file__).parents[1] / 'tools/evaluate_candidate_filter.py')
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def test_full_source_filter_is_independent_of_labels_and_preserves_uncertain(tmp_path, monkeypatch):
    source = tmp_path / 'source.mp4'
    source.write_bytes(b'fixture')
    examples = {'game_id': 'g', 'split': 'development', 'sources': [
        {'id': 's', 'path': str(source), 'name': source.name, 'size_bytes': 7}],
        'examples': [{'id': 'edit1', 'source_id': 's', 'start_s': 15., 'end_s': 18.,
                      'use_for_boundary_training': True}]}
    events = [{'source_id': 's', 't': t, 'source': 'rim', 'proposal_id': str(t)} for t in [4., 16., 30.]]
    calibration = {'s': {'box': [1, 2, 3, 4], 'opening': [2, 3, 4]}}
    for name, value in [('examples', examples), ('events', events), ('calibration', calibration)]:
        (tmp_path / f'{name}.json').write_text(json.dumps(value))
    monkeypatch.setattr(audit.ffmpeg, 'probe_duration', lambda p: 40.)
    monkeypatch.setattr(audit.ffmpeg, 'probe_dimensions', lambda p: (1920, 1080))
    seen = []
    def fake_filter(path, proposals, box, duration, dims, **kwargs):
        assert kwargs['keep_uncertain'] is True
        seen.append([event.t for event in proposals])
        result = [replace(e, verification_status='verified_make' if e.t == 4 else 'uncertain') for e in proposals]
        for event in result:
            kwargs['diagnostics_cb']({'reason': event.verification_status})
        return result
    monkeypatch.setattr(audit, 'filter_candidates', fake_filter)
    def run(out):
        monkeypatch.setattr(sys, 'argv', ['audit', '--examples', str(tmp_path/'examples.json'),
                           '--events', str(tmp_path/'events.json'), '--calibration', str(tmp_path/'calibration.json'),
                           '--out', str(out)])
        audit.main()
        return json.loads((out/'all-plan.json').read_text())
    first = run(tmp_path/'first')
    report = json.loads((tmp_path/'first/report.json').read_text())
    assert report['policies']['all']['selected_time_coverage'] == 1
    assert report['policies']['verified_only']['selected_time_coverage'] == 0
    assert len(json.loads((tmp_path/'first/events.json').read_text())) == 3
    examples['examples'][0].update(start_s=32., end_s=35.)
    (tmp_path/'examples.json').write_text(json.dumps(examples))
    assert run(tmp_path/'second') == first
    assert seen == [[4., 16., 30.], [4., 16., 30.]]
    import pytest
    with pytest.raises(FileExistsError):
        run(tmp_path/'first')
