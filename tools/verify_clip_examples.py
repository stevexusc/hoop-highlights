"""Validate local sources and exercise scoring; self-checks are NOT detector results."""
import argparse
import json
import subprocess
from pathlib import Path

from hoopclips.clip_examples import score


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--examples', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        parser.error('refusing to overwrite report')
    data = json.loads(args.examples.read_text())
    sources = []
    for source in data['sources']:
        path = Path(source['path'])
        assert path.stat().st_size == source['size_bytes'], f'source changed: {path}'
        probe = json.loads(subprocess.check_output([
            'ffprobe','-v','error','-select_streams','v:0','-show_entries',
            'stream=duration,width,height,r_frame_rate','-of','json',str(path)
        ], timeout=30))['streams'][0]
        for example in data['examples']:
            if example['source_id'] == source['id']:
                assert 0 <= example['start_s'] < example['end_s'] <= float(probe['duration'])
        sources.append({'id':source['id'], **probe})
    predictions = {'game_id':data['game_id'], 'timebase':'original_source_seconds',
                   'clips':[{'source_id':e['source_id'],'start_s':e['start_s'],'end_s':e['end_s']}
                            for e in data['examples'] if e['use_for_boundary_training']]}
    exact = score(data,predictions)
    empty = score(data,{**predictions,'clips':[]})
    assert abs(exact['selected_time_coverage']-1) < 1e-9
    assert abs(exact['mean_best_iou']-1) < 1e-9
    assert empty['covered_seconds'] == 0
    assert exact['precision'] is None and exact['made_basket_recall'] is None
    report = {'kind':'data_integrity_and_scorer_self_check_NOT_detector_evaluation',
              'sources':sources, 'example_count':len(data['examples']),
              'exact_reference_self_check':exact,'empty_prediction_self_check':empty}
    args.out.parent.mkdir(parents=True,exist_ok=True)
    with args.out.open('x') as f:
        f.write(json.dumps(report,indent=2)+'\n')
    print(json.dumps({'sources_validated':len(sources),'examples':len(data['examples']),
                      'boundary_examples':exact['target_edit_count'],
                      'context_examples':exact['retimed_context_count'],
                      'selected_seconds':exact['selected_seconds'],'report':str(args.out)},indent=2))


if __name__ == '__main__':
    main()
