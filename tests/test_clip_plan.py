from copy import deepcopy

import pytest

from hoopclips.clip_plan import merge_overlapping_clips


def payload(ranges):
    return {'timebase':'original_source_seconds','game_id':'test',
            'clips':[dict(source_id=s,start_s=a,end_s=b,verification_status='uncertain') for s,a,b in ranges]}


def test_overlap_reduces_repeated_footage_preserves_provenance_and_input():
    raw=payload([('a',4,12),('a',0,8),('a',12,16)])
    original=deepcopy(raw)
    out=merge_overlapping_clips(raw)
    assert raw==original
    assert len(out['clips'])==1
    clip=out['clips'][0]
    assert (clip['start_s'],clip['end_s'])==(0,16)
    assert sorted(clip['candidate_indices'])==[0,1,2]
    assert clip['candidate_statuses']==['uncertain']*3


def test_cap_separate_sources_and_gaps():
    raw=payload([('a',0,8),('a',7,15),('a',14,22),('b',0,8),('a',25,33)])
    out=merge_overlapping_clips(raw)
    assert [(c['source_id'],c['start_s'],c['end_s']) for c in out['clips']]==[
        ('a',0,15),('a',14,22),('a',25,33),('b',0,8)]
    # Every original selected time remains covered. No gaps were bridged.
    for s in ('a','b'):
        for tick in range(340):
            t=tick/10
            before=any(c['source_id']==s and c['start_s']<=t<c['end_s'] for c in raw['clips'])
            after=any(c['source_id']==s and c['start_s']<=t<c['end_s'] for c in out['clips'])
            assert before==after


def test_long_input_and_empty_are_preserved():
    assert merge_overlapping_clips(payload([]))['clips']==[]
    out=merge_overlapping_clips(payload([('a',0,30)]))
    assert out['clips'][0]['end_s']==30


@pytest.mark.parametrize('a,b',[(0,float('nan')),(-1,5),(5,5),(10,2),(True,5)])
def test_invalid_intervals(a,b):
    with pytest.raises(ValueError):merge_overlapping_clips(payload([('a',a,b)]))


@pytest.mark.parametrize('cap',[0,-1,float('inf'),float('nan'),True])
def test_invalid_cap(cap):
    with pytest.raises(ValueError):merge_overlapping_clips(payload([]),max_duration_s=cap)


def test_wrong_timebase():
    with pytest.raises(ValueError):merge_overlapping_clips({'clips':[]})


def test_optional_lead_in_keeps_tail_and_clamps_at_source_start():
    raw=payload([('a',1,9),('b',10,18)])
    out=merge_overlapping_clips(raw,lead_in_s=2)
    assert [(c['start_s'],c['end_s']) for c in out['clips']]==[(0,9),(8,18)]
    assert raw['clips'][0]['start_s']==1
    assert out['planner']['lead_in_s']==2


@pytest.mark.parametrize('lead',[-1,float('nan'),float('inf'),True])
def test_invalid_lead_in(lead):
    with pytest.raises(ValueError):merge_overlapping_clips(payload([]),lead_in_s=lead)


def test_real_source_local_render_cli(game_video,tmp_path):
    import json
    import subprocess
    import sys
    from pathlib import Path
    from hoopclips import ffmpeg

    predictions=tmp_path/'predictions.json'
    predictions.write_text(json.dumps(payload([('a',1,3),('a',2,4)])))
    sources=tmp_path/'sources.json'
    # No reference edit intervals are supplied to the rendering path.
    sources.write_text(json.dumps({'sources':[{'id':'a','path':str(game_video),
                                               'size_bytes':game_video.stat().st_size}]}))
    out=tmp_path/'rendered'
    command=[sys.executable,str(Path(__file__).resolve().parents[1]/'tools/plan_auto_clips.py'),
             '--predictions',str(predictions),'--sources',str(sources),'--out',str(out),'--render']
    result=subprocess.run(command,capture_output=True,text=True,timeout=60)
    assert result.returncode==0,result.stderr
    plan=json.loads((out/'plan.json').read_text())
    assert len(plan['clips'])==1
    assert plan['clips'][0]['candidate_indices']==[0,1]
    assert ffmpeg.probe_duration(out/'clip-0001.mp4')==pytest.approx(3,abs=.1)
    retry=subprocess.run(command,capture_output=True,text=True,timeout=30)
    assert retry.returncode!=0
    assert 'already exists' in retry.stderr
