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
