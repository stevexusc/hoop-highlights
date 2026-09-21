import json

import pytest

from hoopclips.clip_examples import import_edit, score


@pytest.fixture
def recovery(tmp_path):
    source = tmp_path/'source.mp4'
    source.write_bytes(b'fixture identity only; no decoding')
    clips = []
    for i,(start,end,speed,pos) in enumerate([(10,14,1,0),(14,18,20,4),(18,22,1,4.2)],1):
        clips.append(dict(index=i,source=str(source),source_start_s=start,source_end_s=end,
                          duration_s=(end-start)/speed,speed=speed,timeline_start_s=pos))
    path=tmp_path/'recovery.json'
    path.write_text(json.dumps(dict(duration_s=8.2,clips=clips)))
    return path


def predictions(data, intervals):
    return dict(game_id=data['game_id'],timebase='original_source_seconds',
                clips=[dict(source_id=data['sources'][0]['id'],start_s=a,end_s=b) for a,b in intervals])


def test_import_preserves_source_times_and_weak_label_scope(recovery):
    data=import_edit(recovery,game_id='game-one')
    assert len(data['examples'])==3
    assert [e['use_for_boundary_training'] for e in data['examples']]==[True,False,True]
    assert data['examples'][0]['start_s']==10
    assert all(e['made_basket'] is None and e['basket_time_s'] is None for e in data['examples'])
    assert data['split_group']=='game-one'
    assert data['unselected_footage_label']=='unknown'


def test_score_exact_duplicate_and_wrong_source_times(recovery):
    data=import_edit(recovery,game_id='game-one')
    result=score(data,predictions(data,[(10,14),(18,22),(10,14)]))
    assert result['selected_time_coverage']==1
    assert result['mean_best_iou']==1
    assert result['selected_seconds']==8
    assert result['covered_seconds']==8
    assert result['predicted_review_seconds']==12
    assert result['precision'] is None
    assert score(data,predictions(data,[(0,4)]))['selected_time_coverage']==0


def test_long_clip_is_not_perfect_boundary_match(recovery):
    data=import_edit(recovery,game_id='game-one')
    result=score(data,predictions(data,[(0,100)]))
    assert result['selected_time_coverage']==1
    assert result['mean_best_iou']==pytest.approx(.04)
    assert result['made_basket_recall'] is None


def test_fast_forward_context_is_not_a_training_or_evaluation_target(recovery):
    data=import_edit(recovery,game_id='game-one')
    context=data['examples'][1]
    assert context['use_for_boundary_training'] is False
    result=score(data,predictions(data,[(context['start_s'],context['end_s'])]))
    assert result['target_edit_count']==2
    assert result['retimed_context_count']==1
    assert result['selected_time_coverage']==0
    assert context['id'] not in {e['id'] for e in result['edits']}
    assert context['made_basket'] is None  # excluded is not a negative label


@pytest.mark.parametrize('field,value',[('source_start_s',float('nan')),('speed',0),('timeline_start_s',99),('source_end_s',1)])
def test_bad_recovery_rejected(recovery,field,value):
    raw=json.loads(recovery.read_text());raw['clips'][0][field]=value
    recovery.write_text(json.dumps(raw))
    with pytest.raises(ValueError):import_edit(recovery,game_id='game-one')


@pytest.mark.parametrize('field,value',[('game_id','another-game'),('timebase','merged_video_seconds')])
def test_coordinate_and_game_mismatch_rejected(recovery,field,value):
    data=import_edit(recovery,game_id='game-one');p=predictions(data,[(10,14)]);p[field]=value
    with pytest.raises(ValueError):score(data,p)


def test_unknown_source_rejected(recovery):
    data=import_edit(recovery,game_id='game-one');p=predictions(data,[(10,14)])
    p['clips'][0]['source_id']='wrong'
    with pytest.raises(ValueError):score(data,p)
