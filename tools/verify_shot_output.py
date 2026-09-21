"""Validate emitted shot clips against their manifests and optional human benchmarks.

PYTHONPATH=src .venv/bin/python tools/verify_shot_output.py --workdir <audit-output>
Add --render to create local contact sheets for benchmark-matched emitted clips.
This checks media/timing integrity, not whether every candidate is a genuine basket.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess

from hoopclips import ffmpeg, manual_benchmarks
from hoopclips.events import load_events


def validate(workdir: Path, render: bool = False) -> dict:
    events = load_events(workdir / "candidates.json")
    manifest = json.loads((workdir / "clips.json").read_text())
    parts = json.loads((workdir / "source_parts.json").read_text())["parts"]
    records = manifest["clips"]
    errors = []

    def inspect(record):
        paths = [workdir / folder / record["name"] for folder in
                 ("review", "confirmed", "unavailable")]
        paths = [p for p in paths if p.exists()]
        if len(paths) != 1:
            return record["index"], None, f"expected one media file, found {len(paths)}"
        try:
            return record["index"], ffmpeg.probe_duration(paths[0]), None
        except ffmpeg.FFmpegError as exc:
            return record["index"], None, str(exc)

    with ThreadPoolExecutor(max_workers=4) as executor:
        durations = {index: (duration, error) for index, duration, error in
                     executor.map(inspect, records)}
    for record in records:
        index = record["index"]
        event = events[index - 1]
        duration, error = durations[index]
        if error:
            errors.append({"index": index, "error": error})
        elif abs(duration - (record["end"] - record["start"])) > 0.2:
            errors.append({"index": index, "error": "encoded duration disagrees with manifest"})
        if record["t"] != event.t or record.get("proposal_id") != event.proposal_id:
            errors.append({"index": index, "error": "event identity mismatch"})
        if abs(record["anchor_t"] - event.anchor_t) > 1e-6:
            errors.append({"index": index, "error": "incorrect cutting anchor"})
        if event.source_part is not None:
            part = parts[event.source_part]
            if (record["start"] < part["offset"] - 1e-6 or
                    record["end"] > part["offset"] + part["duration"] + 1e-6):
                errors.append({"index": index, "error": "clip crosses a source-part boundary"})
    benchmark = workdir / manual_benchmarks.REPORT_FILENAME
    score = json.loads(benchmark.read_text()) if benchmark.exists() else {}
    matches = []
    for match in score.get("matches", []):
        nearest = min(records, key=lambda r: abs(r["anchor_t"] - match["detected"]))
        mark = match["truth"]
        row = {"mark": mark, "clip": nearest["name"], "status": nearest["verification_status"],
               "anchor_error_s": nearest["anchor_t"] - mark,
               "seconds_before_mark": mark - nearest["start"],
               "seconds_after_mark": nearest["end"] - mark,
               "duration_s": durations[nearest["index"]][0]}
        matches.append(row)
        if render:
            path = next(workdir / folder / nearest["name"] for folder in
                        ("review", "confirmed", "unavailable")
                        if (workdir / folder / nearest["name"]).exists())
            target = workdir / "verification-frames"
            target.mkdir(exist_ok=True)
            subprocess.run([ffmpeg.ffmpeg_path(), "-i", str(path), "-vf",
                            "fps=2,scale=480:-2,tile=4x4", "-frames:v", "1",
                            "-loglevel", "error", "-y", str(target / (path.stem + ".jpg"))],
                           check=True)
            part_index, hoop = nearest.get("source_part"), nearest.get("hoop_id")
            openings = parts[part_index].get("openings", []) if part_index is not None else []
            if hoop is not None and hoop < len(openings) and openings[hoop]:
                left, right, plane = openings[hoop]
                width, height = ffmpeg.probe_dimensions(path)
                side = min(width, height, int(max(120, (right - left) * 4)))
                x = max(0, min(width - side, int((left + right - side) / 2)))
                y = max(0, min(height - side, int(plane - side / 2)))
                seek = max(0, nearest["anchor_t"] - nearest["start"] - 0.5)
                subprocess.run([ffmpeg.ffmpeg_path(), "-ss", str(seek), "-t", str(16 / 15),
                                "-i", str(path), "-vf",
                                f"crop={side}:{side}:{x}:{y},fps=15,scale=330:330,tile=4x4",
                                "-frames:v", "1", "-loglevel", "error", "-y",
                                str(target / (path.stem + "-rim.jpg"))], check=True)
    report = {"clip_count": len(records), "event_count": len(events), "errors": errors,
              "boundary_truncated_count": sum(r.get("boundary_truncated", False) for r in records),
              "encoded_total_seconds": sum(d for d, e in durations.values() if d is not None),
              "benchmark_matches": matches,
              "limitation": "Media integrity and labelled-positive timing only; not make precision."}
    (workdir / "output_verification.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workdir", type=Path, required=True)
    parser.add_argument("--render", action="store_true")
    args = parser.parse_args()
    result = validate(args.workdir, args.render)
    print(json.dumps(result, indent=2))
    raise SystemExit(bool(result["errors"]))
