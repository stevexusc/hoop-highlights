"""Audit trajectory filtering of frozen proposals, independent of edit targets."""
import argparse
from collections import Counter
from dataclasses import asdict
import hashlib
import json
from pathlib import Path

from hoopclips import ffmpeg
from hoopclips.calibration import CalibrationSchedule
from hoopclips.clip_examples import score
from hoopclips.clip_plan import merge_overlapping_clips
from hoopclips.detectors.passthrough import filter_candidates
from hoopclips.events import CandidateEvent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--examples', type=Path, required=True)
    parser.add_argument('--events', type=Path, required=True)
    parser.add_argument('--calibration', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--source-id', help='Optional whole-source pilot; never select by edit times')
    args = parser.parse_args()
    data = json.loads(args.examples.read_text())
    events = json.loads(args.events.read_text())
    calibration = json.loads(args.calibration.read_text())
    sources = [s for s in data['sources'] if not args.source_id or s['id'] == args.source_id]
    if not sources:
        parser.error('unknown source ID')
    args.out.mkdir(parents=True, exist_ok=False)
    refined, diagnostics, clips = [], [], []
    for source in sources:
        key, path = source['id'], Path(source['path'])
        if path.stat().st_size != source['size_bytes']:
            raise ValueError('source size changed')
        proposals = [CandidateEvent(**{k: v for k, v in row.items() if k != 'source_id'})
                     for row in events if row['source_id'] == key]
        geometry = calibration[key]
        dims = ffmpeg.probe_dimensions(path)
        schedule = CalibrationSchedule(geometry, dims)
        initial_box, initial_opening = schedule(0)
        def record(row):
            diagnostics.append({'source_id': key, **row})
            print(f"{source['name']}: {len(diagnostics)} {row['reason']}", flush=True)
        duration = ffmpeg.probe_duration(path)
        results = filter_candidates(path, proposals, initial_box, duration,
                                    dims, opening=initial_opening,
                                    geometry_at=schedule if 'checkpoints' in geometry else None,
                                    keep_uncertain=True, diagnostics_cb=record)
        refined.extend({'source_id': key, **asdict(event)} for event in results)
        clips.extend({'source_id': key, 'start_s': max(0, event.anchor_t-4),
                      'end_s': min(duration, event.anchor_t+4),
                      'verification_status': event.verification_status} for event in results)
    # Only now consult the selected intervals, for evaluation, never filtering.
    selected_ids = {s['id'] for s in sources}
    targets = {**data, 'sources': sources,
               'examples': [e for e in data['examples'] if e['source_id'] in selected_ids]}
    reports = {}
    for policy in ('all', 'verified_only'):
        predictions = {'game_id': data['game_id'], 'timebase': 'original_source_seconds',
                       'clips': [c for c in clips if policy == 'all' or c['verification_status'] == 'verified_make']}
        plan = merge_overlapping_clips(predictions, max_duration_s=20, lead_in_s=2)
        reports[policy] = {**score(targets, plan), 'clip_count': len(plan['clips'])}
        (args.out / f'{policy}-plan.json').write_text(json.dumps(plan, indent=2)+'\n')
    for name, value in [('events', refined), ('diagnostics', diagnostics), ('report', {
            'scope': 'whole sources, development only; supplied geometry (static or source-local checkpoints)',
            'input_sha256': {name: hashlib.sha256(path.read_bytes()).hexdigest()
                             for name, path in [('examples', args.examples), ('events', args.events),
                                                ('calibration', args.calibration)]},
            'calibration': {s['id']: calibration[s['id']] for s in sources},
            'planner': {'lead_in_s': 2, 'max_duration_s': 20},
            'source_ids': sorted(selected_ids), 'outcomes': dict(Counter(d['reason'] for d in diagnostics)),
            'policies': reports})]:
        (args.out / f'{name}.json').write_text(json.dumps(value, indent=2)+'\n')


if __name__ == '__main__':
    main()
