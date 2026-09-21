"""Source-local automatic clip plans with bounded, coverage-preserving overlap merging.

This stage changes packaging, not shot classification. It needs no human reference
times and never discards uncertain candidates. Existing event/review manifests stay
untouched: a planned clip may represent several candidates.
"""
from __future__ import annotations

import math
from collections import defaultdict


def merge_overlapping_clips(predictions: dict, *, max_duration_s: float = 20.0,
                            lead_in_s: float = 0.0) -> dict:
    """Merge overlapping/touching clips of one source up to a viewing-duration cap.

    Keep distinct sources separate, reject malformed intervals, preserve input order
    across sources, and retain input indices for downstream human decisions. The cap
    limits NEW merges; already-long input clips are not truncated or silently dropped.
    Deliberately do not bridge gaps or merge a chain into a whole-game clip.
    """
    if predictions.get('timebase') != 'original_source_seconds':
        raise ValueError('clip planning requires original_source_seconds')
    if isinstance(max_duration_s,bool) or not math.isfinite(max_duration_s) or max_duration_s <= 0:
        raise ValueError('max_duration_s must be finite and positive')
    if isinstance(lead_in_s,bool) or not math.isfinite(lead_in_s) or lead_in_s < 0:
        raise ValueError('lead_in_s must be finite and nonnegative')
    grouped = defaultdict(list)
    for index, clip in enumerate(predictions['clips']):
        source = clip['source_id']
        if not isinstance(source,str) or not source:
            raise ValueError('source_id must be a nonempty string')
        start,end = clip['start_s'],clip['end_s']
        if any(isinstance(x,bool) or not isinstance(x,(int,float)) or not math.isfinite(x) for x in (start,end)):
            raise ValueError('clip boundaries must be finite numbers')
        if not 0 <= start < end:
            raise ValueError('invalid clip interval')
        grouped[source].append({'source_id':source,'start_s':max(0,start-lead_in_s),'end_s':end,
                                'candidate_indices':[index],
                                'candidate_statuses':[clip.get('verification_status','unknown')]})
    output = []
    for source, clips in grouped.items():
        merged = []
        for clip in sorted(clips,key=lambda c:(c['start_s'],c['end_s'])):
            previous = merged[-1] if merged else None
            if (previous is not None and clip['start_s'] <= previous['end_s']
                    and max(previous['end_s'],clip['end_s'])-previous['start_s'] <= max_duration_s):
                previous['end_s'] = max(previous['end_s'],clip['end_s'])
                previous['candidate_indices'].extend(clip['candidate_indices'])
                previous['candidate_statuses'].extend(clip['candidate_statuses'])
            else:
                merged.append(clip)
        output.extend(merged)
    return {**{k:v for k,v in predictions.items() if k!='clips'},
            'planner':{'version':1,'method':'bounded_overlap_union','max_duration_s':max_duration_s,
                       'lead_in_s':lead_in_s},
            'clips':output}
