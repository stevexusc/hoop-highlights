"""Unit tests for confirm's --keep spec parsing, incl. the dedupe fix.

Duplicate indices ('1,1') or overlapping ranges ('1-3,2') used to pass through and make
confirm try to move the same clip twice — the second move crashed (exit 1). The parser now
dedupes while preserving order.
"""
from hoopclips.pipeline import PipelineError, _parse_keep

import pytest


def test_all_returns_available_unchanged():
    assert _parse_keep("all", [1, 2, 3]) == [1, 2, 3]


def test_indices_and_ranges():
    assert _parse_keep("1,3-5,7", [1, 2, 3, 4, 5, 6, 7]) == [1, 3, 4, 5, 7]


def test_dedupes_preserving_order():
    assert _parse_keep("1,1", [1, 2, 3]) == [1]
    assert _parse_keep("1-3,2", [1, 2, 3, 4]) == [1, 2, 3]
    assert _parse_keep("3,1,3", [1, 2, 3]) == [3, 1]


def test_bad_range_and_value_raise():
    with pytest.raises(PipelineError):
        _parse_keep("5-2", [1, 2, 3, 4, 5])
    with pytest.raises(PipelineError):
        _parse_keep("x", [1, 2, 3])
