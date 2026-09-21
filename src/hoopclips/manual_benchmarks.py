"""Durable, local accuracy benchmarks created from in-browser manual marks.

Human marks are ground truth, never synthetic detector output. They stay in the workdir
and are matched only against a later auto-label run of the same uploaded video parts.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from hoopclips.events import CandidateEvent


FILENAME = "manual_benchmarks.json"
REPORT_FILENAME = "manual_benchmark_report.json"
MATCH_WINDOW_SECONDS = 1.0


def part_identity(paths: list[Path]) -> list[dict[str, int | str]]:
    """A cheap stable identity for an uploaded game without hashing multi-GB footage."""
    return [
        {"name": Path(path).name, "size": Path(path).stat().st_size}
        for path in paths
    ]


def record_manual_tags(
    workdir: Path, paths: list[Path], events: list[CandidateEvent], *,
    label_scope: str = "unknown", exhaustive_ranges: list[list[float]] | None = None,
) -> int:
    """Upsert manual made-basket tags as the truth set for these video parts."""
    workdir = Path(workdir)
    if label_scope not in {"unknown", "selected_player", "examples", "all_baskets"}:
        raise ValueError("unrecognized manual label scope")
    ranges = exhaustive_ranges or []
    if any(len(r) != 2 or not all(math.isfinite(x) for x in r) or not 0 <= r[0] < r[1] for r in ranges):
        raise ValueError("exhaustive ranges must be finite increasing time pairs")
    identity = part_identity(paths)
    payload = _load(workdir / FILENAME, {"version": 1, "benchmarks": []})
    records = payload.get("benchmarks")
    if not isinstance(records, list):
        records = []
        payload["benchmarks"] = records
    record = {
        "parts": identity,
        "events": [{"t": round(event.t, 3), "note": event.note} for event in events],
        "match_window_s": MATCH_WINDOW_SECONDS,
        "label_scope": label_scope,
        "exhaustive_ranges": ranges,
    }
    for index, existing in enumerate(records):
        if existing.get("parts") == identity:
            records[index] = record
            break
    else:
        records.append(record)
    _write(workdir / FILENAME, payload)
    return len(events)


def match_times(truth: list[float], predicted: list[float], window: float) -> list[tuple[int, int]]:
    """Maximum match count, then minimum total timing error, independent of input order.

    For sorted one-dimensional times an optimal assignment never needs crossing edges.
    Dynamic programming therefore gives exact matching without a graph dependency.
    """
    expected = sorted(enumerate(truth), key=lambda item: (item[1], item[0]))
    observed = sorted(enumerate(predicted), key=lambda item: (item[1], item[0]))
    previous = [(0, 0.0)] * (len(observed) + 1)
    directions = [bytearray(len(observed) + 1) for _ in range(len(expected) + 1)]
    for i, (_, t) in enumerate(expected, 1):
        current = [(0, 0.0)]
        for j, (_, p) in enumerate(observed, 1):
            choices = [(previous[j], 1), (current[j - 1], 2)]
            if abs(t - p) <= window:
                count, error = previous[j - 1]
                choices.append(((count + 1, error - abs(t - p)), 3))
            best, direction = max(choices, key=lambda item: (item[0], item[1]))
            current.append(best)
            directions[i][j] = direction
        previous = current
    pairs = []
    i, j = len(expected), len(observed)
    while i and j:
        direction = directions[i][j]
        if direction == 3:
            pairs.append((expected[i - 1][0], observed[j - 1][0]))
            i, j = i - 1, j - 1
        elif direction == 1:
            i -= 1
        else:
            j -= 1
    return list(reversed(pairs))


def score_auto_labels(
    workdir: Path, paths: list[Path], events: list[CandidateEvent]
) -> dict | None:
    """Score an auto-label run against matching human tags, if they exist.

    Matching maximizes one-to-one matches then minimizes timing error within one second.
    Precision is reported only where all baskets have been labelled.
    """
    workdir = Path(workdir)
    identity = part_identity(paths)
    payload = _load(workdir / FILENAME, {"version": 1, "benchmarks": []})
    records = payload.get("benchmarks", [])
    if not isinstance(records, list):
        return None
    benchmark = next(
        (
            item for item in records
            if isinstance(item, dict) and item.get("parts") == identity
        ),
        None,
    )
    if benchmark is None:
        return None
    try:
        truth = [float(item["t"]) for item in benchmark.get("events", [])]
    except (TypeError, ValueError, KeyError):
        return None
    predicted = [float(event.anchor_t) for event in events]
    window = float(benchmark.get("match_window_s", MATCH_WINDOW_SECONDS))
    pairs = match_times(truth, predicted, window)
    unused_predictions = set(range(len(predicted))) - {p for _, p in pairs}
    matched_truth = {t for t, _ in pairs}
    matches = [{"truth": truth[t], "detected": predicted[p]} for t, p in pairs]
    missed = [t for i, t in enumerate(truth) if i not in matched_truth]
    true_positive = len(matches)
    false_negative = len(missed)
    scope = benchmark.get("label_scope", "unknown")
    ranges = benchmark.get("exhaustive_ranges", [])
    in_scope = lambda t: scope == "all_baskets" or any(a <= t <= b for a, b in ranges)
    scoped_truth = [t for t in truth if in_scope(t)]
    scoped_predictions = [t for t in predicted if in_scope(t)]
    scoped_pairs = match_times(scoped_truth, scoped_predictions, window)
    scoped_matched_predictions = {p for _, p in scoped_pairs}
    precision = (len(scoped_pairs) / len(scoped_predictions) if scoped_predictions else 0.0) if scope == "all_baskets" or ranges else None
    recall = true_positive / (true_positive + false_negative) if true_positive + false_negative else 0.0
    scoped_recall = len(scoped_pairs) / len(scoped_truth) if scoped_truth else 0.0
    f1 = (2 * precision * scoped_recall / (precision + scoped_recall)
          if precision + scoped_recall else 0.0) if precision is not None else None
    clips = _load(workdir / "clips.json", {}).get("clips", [])
    # Only use the manifest when it represents these exact event identities/times.
    current_clips = len(clips) == len(events) and all(
        c.get("t") == e.t and c.get("proposal_id", "") == e.proposal_id
        for c, e in zip(clips, sorted(events, key=lambda e: e.t))
    )
    covered = [t for t in truth if any(c["start"] <= t <= c.get("end", c["t"] + c["post"])
                                      for c in clips)] if current_clips else None
    verified = [e.anchor_t for e in events if e.verification_status == "verified_make"]
    scoped_verified = [t for t in verified if in_scope(t)]
    verified_pairs = match_times(scoped_truth, scoped_verified, window)
    report = {
        "version": 1,
        "parts": identity,
        "match_window_s": window,
        "truth_count": len(truth),
        "detected_count": len(predicted),
        "matched_count": true_positive,
        "label_scope": scope,
        "precision": round(precision, 3) if precision is not None else None,
        "recall": round(recall, 3),
        "f1": round(f1, 3) if f1 is not None else None,
        "matches": matches,
        "missed_truth": missed,
        "false_positive_detections": [t for index, t in enumerate(scoped_predictions)
                                      if index not in scoped_matched_predictions],
        "unmatched_detections": [predicted[index] for index in sorted(unused_predictions)],
        "trigger_matched_count": len(match_times(truth, [e.t for e in events], window)),
        "verified_matched_count": len(match_times(truth, verified, window)),
        "verified_count": len(verified),
        "verified_precision": (round(len(verified_pairs) / len(scoped_verified), 3)
                               if scoped_verified else 0.0) if precision is not None else None,
        "uncertain_count": sum(e.verification_status == "uncertain" for e in events),
        "mean_absolute_error_s": round(sum(abs(m["truth"] - m["detected"]) for m in matches) / len(matches), 3) if matches else None,
        "clip_covered_marks": covered,
    }
    _write(workdir / REPORT_FILENAME, report)
    return report


def _load(path: Path, default: dict) -> dict:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else default
    except (OSError, ValueError, TypeError):
        return default


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n")
