"""Review scaffolding must not manufacture semantic ground truth."""
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('prepare_edit_review', Path(__file__).parents[1] / 'tools/prepare_edit_review.py')
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)


def example(index=1, speed=1, enabled=True):
    return dict(id=f'game:edit:{index}', edit_index=index, source_id='s', start_s=10.,
                end_s=11.1, playback_speed=speed, use_for_boundary_training=enabled)


def test_excludes_retimed_and_preserves_source_time():
    data = {'examples': [example(), example(8, 20, False), example(10, 20, False)]}
    rows = review.review_rows(data)
    assert len(rows) == 1
    assert rows[0]['sample_times_s'] == [10., 10.5, 11.]
    assert rows[0]['eligible_for_semantic_training'] is False
    assert rows[0]['annotation_origin'] == 'ai_proposal'
    assert rows[0]['trusted_player'] is None
    assert rows[0]['basket_time_bracket_s'] is None
    assert 'annotation_origin' not in data['examples'][0]


@pytest.mark.parametrize('step', [0, -1, float('nan'), float('inf')])
def test_invalid_sampling(step):
    with pytest.raises(ValueError):
        review.review_rows({'examples': [example()]}, step)


@pytest.mark.parametrize('speed', [20, float('nan'), float('inf')])
def test_retimed_cannot_be_enabled_accidentally(speed):
    with pytest.raises(ValueError, match='retimed'):
        review.review_rows({'examples': [example(speed=speed)]})


def test_sample_times_do_not_include_exclusive_end():
    item = {**example(), 'end_s': 11.}
    assert review.review_rows({'examples': [item]})[0]['sample_times_s'] == [10., 10.5]


def test_fractional_roundoff_never_samples_exclusive_end():
    item = {**example(), 'start_s': 185.2, 'end_s': 186.8}
    times = review.review_rows({'examples': [item]}, 1/15)[0]['sample_times_s']
    assert all(t < item['end_s'] for t in times)
    assert len(times) == 24
    assert times[-1] == pytest.approx(186.7333333333)


def test_real_crop_review(tmp_path, rim_make_video):
    import json
    pillow = pytest.importorskip('PIL.Image')
    data = {'game_id': 'test', 'sources': [{'id': 's', 'path': str(rim_make_video),
                                         'size_bytes': rim_make_video.stat().st_size}],
            'examples': [{**example(), 'start_s': 0., 'end_s': .15}]}
    out = tmp_path/'review'
    review.prepare(data, out, .1, (0, 0, 30, 30))
    manifest = json.loads((out/'annotations.json').read_text())
    assert manifest['crop_xywh'] == [0, 0, 30, 30]
    assert manifest['annotations'][0]['sample_times_s'] == [0., .1]
    with pillow.open(out/'edit-01.jpg') as image:
        assert image.size == (1920, 292)
    with pytest.raises(FileExistsError):
        review.prepare(data, out, .1, (0, 0, 30, 30))
    with pytest.raises(ValueError, match='outside'):
        review.prepare(data, tmp_path/'invalid', .1, (0, 0, 99999, 99999))
    assert not (tmp_path/'invalid').exists()
