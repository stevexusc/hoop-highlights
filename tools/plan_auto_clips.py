"""Plan less repetitive automatic clips; optionally render directly from source files."""
import argparse
import json
from pathlib import Path

from hoopclips import ffmpeg
from hoopclips.clip_plan import merge_overlapping_clips


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--predictions',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--max-duration',type=float,default=20.)
    p.add_argument('--lead-in',type=float,default=0.,help='additional source-local pre-roll, clamped at source start')
    p.add_argument('--sources',type=Path,help='examples.json supplies source IDs/paths only; reference times are NOT used')
    p.add_argument('--render',action='store_true')
    args=p.parse_args()
    if args.out.exists():p.error('output directory already exists; use a new directory')
    if args.render and not args.sources:p.error('--render requires --sources')
    plan=merge_overlapping_clips(json.loads(args.predictions.read_text()),max_duration_s=args.max_duration,
                                lead_in_s=args.lead_in)
    sources={}
    if args.render:
        sources={s['id']:s for s in json.loads(args.sources.read_text())['sources']}
        durations={}
        for c in plan['clips']:
            source=sources[c['source_id']];path=Path(source['path'])
            if path.stat().st_size!=source['size_bytes']:raise ValueError('source file changed')
            if c['source_id'] not in durations:durations[c['source_id']]=ffmpeg.probe_duration(path)
            if c['end_s']>durations[c['source_id']]+.001:raise ValueError('clip exceeds source duration')
    args.out.mkdir(parents=True)
    (args.out/'plan.json').write_text(json.dumps(plan,indent=2)+'\n')
    if args.render:
        for i,c in enumerate(plan['clips'],1):
            path=Path(sources[c['source_id']]['path'])
            ffmpeg.cut_clip(path,c['start_s'],c['end_s']-c['start_s'],args.out/f'clip-{i:04d}.mp4')
            print(f"cut {i}/{len(plan['clips'])}",flush=True)
    print(f"planned {len(plan['clips'])} clips; {args.out}")


if __name__=='__main__':main()
