"""Human editing intervals for clipping development, not make/non-make labels.

Keep these examples separate from dataset.capture: an edit does not establish the
basket instant, scorer, or that omitted footage is negative. All times are local
to an ORIGINAL source video, never positions in a rendered reel.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError('times and speeds must be finite numbers')
    return float(value)


def import_edit(recovery: Path, *, game_id: str) -> dict:
    """Validate recovered edit metadata and original files; never alter the library."""
    if not game_id.strip():
        raise ValueError('game_id is required to prevent cross-game split leakage')
    raw = json.loads(Path(recovery).read_text())
    sources, examples, indices = {}, [], set()
    timeline = 0.0
    for clip in raw['clips']:
        index = clip['index']
        if isinstance(index, bool) or not isinstance(index, int) or index <= 0 or index in indices:
            raise ValueError('clip indices must be unique positive integers')
        indices.add(index)
        source = Path(clip['source']).resolve(strict=True)
        stat = source.stat()
        if not source.is_file() or stat.st_size == 0:
            raise ValueError('source must be a nonempty file')
        # Name + size are portable between original and uploaded copies. The
        # source path is private; this is an identity hint, not a content hash.
        key = hashlib.sha256(f'{source.name}\0{stat.st_size}'.encode()).hexdigest()[:24]
        identity = {'id': key, 'path': str(source), 'name': source.name, 'size_bytes': stat.st_size}
        if key in sources and sources[key]['path'] != str(source):
            raise ValueError('ambiguous source identity')
        sources[key] = identity
        start, end = _number(clip['source_start_s']), _number(clip['source_end_s'])
        duration, speed = _number(clip['duration_s']), _number(clip['speed'])
        position = _number(clip['timeline_start_s'])
        if start < 0 or end <= start or duration <= 0 or speed <= 0:
            raise ValueError('invalid interval or speed')
        if abs((end-start)/speed-duration) > .001 or abs(position-timeline) > .001:
            raise ValueError('inconsistent source/timeline mapping')
        retimed = abs(speed-1) > .0001
        examples.append({
            'id': f'{game_id}:edit:{index:03d}', 'edit_index': index,
            'source_id': key, 'start_s': start, 'end_s': end,
            'timeline_start_s': position, 'rendered_duration_s': duration,
            'playback_speed': speed, 'selection_label': 'human_selected',
            'editing_role': 'retimed_context' if retimed else 'normal_speed_selection',
            'use_for_boundary_training': not retimed,
            'made_basket': None, 'basket_time_s': None, 'player': None,
            'action': None, 'semantic_review': 'required',
        })
        timeline += duration
    if not examples or abs(timeline-_number(raw['duration_s'])) > .001:
        raise ValueError('empty edit or inconsistent total duration')
    return {
        'schema_version': 1, 'task': 'human_highlight_interval_selection',
        'game_id': game_id, 'split': 'development', 'split_group': game_id,
        'timebase': 'original_source_seconds', 'label_scope': 'selected_examples_only',
        'exhaustive': False, 'unselected_footage_label': 'unknown',
        'provenance': {'type': 'human_imovie_edit', 'recovery_manifest': str(Path(recovery).resolve()),
                       'recovery_sha256': hashlib.sha256(Path(recovery).read_bytes()).hexdigest(),
                       'project_database_sha256': raw.get('database_sha256')},
        'sources': list(sources.values()), 'examples': examples,
    }


def _union(intervals):
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def score(examples: dict, predictions: dict) -> dict:
    """Coverage of selected source seconds. Never infer precision from partial labels.

    Prediction JSON: {timebase: original_source_seconds, game_id: ..., clips:
    [{source_id: ..., start_s: ..., end_s: ...}]}. Convert merged-video offsets
    before calling. A long clip can cover many edits, so best IoU and review
    duration are reported alongside coverage to expose that failure mode.
    """
    if predictions.get('timebase') != 'original_source_seconds' or predictions.get('game_id') != examples['game_id']:
        raise ValueError('prediction game and original-source timebase must match')
    source_ids = {s['id'] for s in examples['sources']}
    proposed = {key: [] for key in source_ids}
    for clip in predictions['clips']:
        key = clip['source_id']
        if key not in source_ids:
            raise ValueError('unknown source_id')
        start, end = _number(clip['start_s']), _number(clip['end_s'])
        if start < 0 or end <= start:
            raise ValueError('invalid predicted interval')
        proposed[key].append((start,end))
    unions = {key: _union(values) for key, values in proposed.items()}
    targets = [e for e in examples['examples'] if e['use_for_boundary_training']]
    details = []
    for e in targets:
        start, end = e['start_s'], e['end_s']
        overlap = lambda a,b: max(0., min(end,b)-max(start,a))
        covered = sum(overlap(a,b) for a,b in unions[e['source_id']])
        best_iou = max((overlap(a,b)/(end-start+b-a-overlap(a,b))
                        for a,b in proposed[e['source_id']]), default=0.)
        details.append({'id':e['id'], 'covered_fraction':covered/(end-start), 'best_iou':best_iou})
    selected_seconds = covered_seconds = 0.
    for key in source_ids:
        truth = _union([(e['start_s'],e['end_s']) for e in targets if e['source_id']==key])
        for start,end in truth:
            selected_seconds += end-start
            covered_seconds += sum(max(0.,min(end,b)-max(start,a)) for a,b in unions[key])
    return {'game_id':examples['game_id'], 'split':examples['split'],
            'target_edit_count':len(targets), 'retimed_context_count':len(examples['examples'])-len(targets),
            'selected_seconds':selected_seconds, 'covered_seconds':covered_seconds,
            'selected_time_coverage':covered_seconds/selected_seconds if selected_seconds else None,
            'edits_at_least_90_percent_covered':sum(d['covered_fraction'] >= .9 for d in details),
            'mean_best_iou':sum(d['best_iou'] for d in details)/len(details) if details else None,
            'predicted_review_seconds':sum(b-a for items in proposed.values() for a,b in items),
            'precision':None, 'made_basket_recall':None,
            'reason':'Human-selected edit intervals are incomplete, non-semantic labels; no true negatives or basket instants.',
            'edits':details}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    imp = sub.add_parser('import-edit')
    imp.add_argument('--recovery', type=Path, required=True)
    imp.add_argument('--game-id', required=True)
    imp.add_argument('--out', type=Path, required=True)
    evaluate = sub.add_parser('score')
    evaluate.add_argument('--examples', type=Path, required=True)
    evaluate.add_argument('--predictions', type=Path, required=True)
    evaluate.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    # Do not overwrite annotations or a previous evaluation accidentally.
    if args.out.exists():
        parser.error(f'output already exists: {args.out}')
    if args.command == 'import-edit':
        result = import_edit(args.recovery, game_id=args.game_id)
    else:
        result = score(json.loads(args.examples.read_text()),json.loads(args.predictions.read_text()))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open('x') as f:
        f.write(json.dumps(result,indent=2)+'\n')
    print(args.out)


if __name__ == '__main__':
    main()
