"""Run independent whole-source rim discovery, then score human edit coverage.

Calibration comes from first-frame geometry, never reference clip timestamps.
Private outputs and resumable detector caches belong under dataset/.
"""
import argparse
import json
import time
from dataclasses import asdict
from pathlib import Path

from hoopclips import ffmpeg
from hoopclips.clip_examples import score
from hoopclips.detectors.rim import RimDetector


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--examples',type=Path,required=True)
    p.add_argument('--calibration',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--proposal-only',action='store_true')
    args=p.parse_args()
    data=json.loads(args.examples.read_text()); calibration=json.loads(args.calibration.read_text())
    args.out.mkdir(parents=True,exist_ok=True)
    predicted=[]; event_rows=[]; started=time.monotonic()
    for source in data['sources']:
        path=Path(source['path']); key=source['id']; geometry=calibration[key]
        assert path.stat().st_size==source['size_bytes']
        duration=ffmpeg.probe_duration(path)
        last={}
        def progress(phase,fraction):
            tick=int(fraction*10)
            if last.get(phase)!=tick:
                print(f'{path.name}: {phase} {fraction:.0%}',flush=True);last[phase]=tick
        events=RimDetector().detect(path,rim=tuple(geometry['box']),opening=geometry['opening'],
                    verify=False,passthrough=not args.proposal_only,
                    cache_dir=args.out/'cache'/key,progress_cb=progress)
        event_rows.extend({'source_id':key,**asdict(e)} for e in events)
        predicted.extend({'source_id':key,'start_s':max(0,e.anchor_t-4),
                          'end_s':min(duration,e.anchor_t+4),'verification_status':e.verification_status}
                         for e in events)
        (args.out/'events.json').write_text(json.dumps(event_rows,indent=2)+'\n')
        print(f'{path.name}: {len(events)} candidates',flush=True)
    predictions={'game_id':data['game_id'],'timebase':'original_source_seconds','clips':predicted}
    report=score(data,predictions)
    report.update(elapsed_s=time.monotonic()-started,proposal_only=args.proposal_only,
                  calibration=calibration,scope='development game, selected primary court hoop')
    (args.out/'predictions.json').write_text(json.dumps(predictions,indent=2)+'\n')
    (args.out/'report.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({k:v for k,v in report.items() if k not in ('edits','calibration')},indent=2),flush=True)


if __name__=='__main__':main()
