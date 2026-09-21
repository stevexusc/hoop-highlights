"""Reproducible local shot audit; original footage/manifests are read-only inputs.

PYTHONPATH=src .venv/bin/python tools/shot_accuracy_audit.py --render
Legacy cached pixel counts nominate candidates; human times only select evaluation windows.
This is a filter pilot, not a claim of fresh end-to-end discovery.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import time
from dataclasses import asdict, replace
from pathlib import Path

from hoopclips import ffmpeg, pipeline, manual_benchmarks
from hoopclips.detectors.passthrough import filter_candidates
from hoopclips.detectors.rim import RimDetector, Sample, verification_key, verification_options


ROOT = Path(__file__).resolve().parents[1]
CASES = [(1, 1183.0), (2, 1601.1), (2, 1932.8), (2, 2254.7), (4, 3374.2), (7, 4787.6)]


def adopt_legacy_diagnostics(workdir, source, parts, calibration):
    """One-time migration of this audit's v1 observations into resumable decisions.

    Restricted to matching source signatures/geometry and completed 30fps-policy checks.
    This never derives predictions from truth labels or reuses pre-upgrade uncertain checks.
    """
    for index, part in enumerate(parts):
        video = source / part["name"]
        signature = {"name": video.name, "size": video.stat().st_size, "mtime_ns": video.stat().st_mtime_ns}
        for hoop, geometry in enumerate(calibration[str(index)]):
            path = workdir / "cache" / (f"rim_part_{index+1:03d}" + ("_hoop_02" if hoop else ""))
            timeline_path, ledger = path / "rim_scan.json", path / "shot_detection_diagnostics.jsonl"
            if not timeline_path.exists() or not ledger.exists():
                continue
            payload = json.loads(timeline_path.read_text())
            box = geometry["box"]
            if any(payload["video"].get(k) != signature[k] for k in ("size", "mtime_ns")) or payload["video"]["box"] != box:
                raise RuntimeError(f"source or geometry changed: {path}")
            samples = sorted([Sample(*s) for seg in payload["segments"].values() for s in seg], key=lambda s: s.t)
            events = [replace(e, proposal_id=hashlib.sha256(json.dumps([signature, box, e.t], sort_keys=True).encode()).hexdigest()[:24],
                              source_part=index, hoop_id=hoop, part_start=0.0, part_end=part["duration"])
                      for e in RimDetector().events_from_timeline(samples, box[2]*box[3])]
            config = verification_options({"opening": geometry.get("opening")})
            key = verification_key(signature, box, events, config)
            records = {}
            for line in ledger.read_text().splitlines():
                try:
                    record = json.loads(line)
                    records[record["proposal_id"]] = record
                except (ValueError, KeyError):
                    continue
            adopted = []
            for event in events:
                r = records.get(event.proposal_id)
                if not r or r.get("verification_key") or r.get("source_signature") != signature or r.get("opening") != config["opening"]:
                    continue
                if r.get("reason") in ("no_crossing_observed", "no_usable_ball_blobs") and not any(a.get("fps") == 30 for a in r["attempts"]):
                    continue
                if r.get("reason") in ("extraction_failure", "no_frames"):
                    continue
                confidence = min(event.confidence, .49)
                if r["outcome"] == "verified_make":
                    last = r["attempts"][-1]
                    matching = [c for c in last.get("crossings", []) if abs(last["start"] + c["crossing_frame"]/last["fps"] - r["crossing_t"]) < 1e-6]
                    if len(matching) != 1:
                        continue
                    confidence = matching[0]["confidence"]
                result = replace(event, crossing_t=r["crossing_t"], verification_status=r["outcome"], confidence=confidence,
                                 note=f"{event.note} [resumed observed decision: {r['reason']}]")
                adopted.append({**r, "verification_key": key, "verification_config": config,
                                "event": asdict(result), "migrated_from": "20260915-shot-audit-v1"})
            if adopted:
                with ledger.open("a") as stream:
                    stream.write("\n".join(json.dumps(r) for r in adopted) + "\n")
                print(f"adopted {len(adopted)} recorded decisions from {path.name}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--render", action="store_true")
    parser.add_argument("--case", type=int)
    parser.add_argument("--calibration", type=Path, help="per-part rim boxes; enables fresh discovery")
    parser.add_argument("--calibration-frames", action="store_true")
    parser.add_argument("--full", action="store_true", help="scan all parts and cut an isolated review set")
    parser.add_argument("--adopt-legacy-diagnostics", action="store_true")
    parser.add_argument("--out", type=Path, default=ROOT / "benchmarks/results/20260915-shot-accuracy/pilot")
    args = parser.parse_args()
    source = ROOT / "out-20260802-player15"
    parts = json.loads((source / "source_parts.json").read_text())["parts"]
    known = json.loads((ROOT / "benchmarks/known_plays.json").read_text())["plays"]
    cases = CASES + [(5, parts[5]["offset"] + play["rim_event_seconds"]) for play in known]
    args.out.mkdir(parents=True, exist_ok=True)
    report = []
    binary = ffmpeg.ffmpeg_path()
    if args.calibration_frames:
        for part in parts:
            # Full-frame overview across the file to check camera placement/drift.
            inputs = []
            for fraction in (0.05, 0.5, 0.95):
                inputs.extend(["-ss", str(part["duration"] * fraction), "-i", str(source / part["name"])])
            subprocess.run([binary, *inputs, "-filter_complex",
                            "[0:v]scale=960:-2[a];[1:v]scale=960:-2[b];[2:v]scale=960:-2[c];[a][b][c]vstack=inputs=3",
                            "-frames:v", "1", "-loglevel", "error", "-y",
                            str(args.out / f"part_{part['index']:02d}_geometry.jpg")], check=True)
        return
    calibration = json.loads(args.calibration.read_text()) if args.calibration else None
    if args.full:
        if not calibration:
            parser.error("--full requires --calibration")
        videos = [source / p["name"] for p in parts]
        if args.adopt_legacy_diagnostics:
            adopt_legacy_diagnostics(args.out, source, parts, calibration)
        options = [{"rims": [tuple(c["box"]) for c in calibration[str(i)]],
                    "openings": [c.get("opening") for c in calibration[str(i)]]}
                   for i in range(len(parts))]
        last_progress = {}
        def progress(phase, fraction):
            step = int(fraction * 20)
            if step != last_progress.get(phase):
                print(f"{phase}: {fraction:.0%}", flush=True)
                last_progress[phase] = step
        started = time.monotonic()
        events = pipeline.detect_video_parts(videos, "rim", args.out, options_by_part=options,
                                               output_video=source / "merged.mp4", verify=False,
                                               progress_cb=progress)
        detected = time.monotonic()
        pipeline.cut(source / "merged.mp4", args.out, progress_cb=progress)
        cut_done = time.monotonic()
        manual_path = source / manual_benchmarks.FILENAME
        if manual_path.exists():
            (args.out / manual_benchmarks.FILENAME).write_bytes(manual_path.read_bytes())
        score = manual_benchmarks.score_auto_labels(args.out, videos, events)
        (args.out / "run.json").write_text(json.dumps({
            "detect_s": detected-started, "cut_s": cut_done-detected,
            "config": calibration, "score": score,
        }, indent=2) + "\n")
        print(json.dumps(score, indent=2), flush=True)
        return
    for case_index, (part_index, mark) in enumerate(cases):
        if args.case is not None and args.case != case_index:
            continue
        part = parts[part_index]
        video = source / part["name"]
        local = mark - part["offset"]
        row = {"case": case_index, "part": part_index, "mark": mark, "local_mark": local,
               "proposal_source": "legacy cached counts, current proposal algorithm",
               "hoops": []}
        for hoop in range(2):
            dirname = f"rim_part_{part_index+1:03d}" + ("_hoop_02" if hoop else "")
            cache_path = source / "cache" / dirname / "rim_scan.json"
            payload = json.loads(cache_path.read_text())
            sig = payload["video"]
            if sig["size"] != video.stat().st_size or sig["mtime_ns"] != video.stat().st_mtime_ns:
                raise RuntimeError(f"stale source signature: {cache_path}")
            box = tuple(sig["box"])
            samples = sorted([Sample(*s) for seg in payload["segments"].values() for s in seg], key=lambda s: s.t)
            events = [replace(e, source_part=part_index, hoop_id=hoop,
                              proposal_id=hashlib.sha256(f"{part['name']}:{hoop}:{e.t}".encode()).hexdigest()[:24])
                      for e in RimDetector().events_from_timeline(samples, box[2] * box[3])
                      if abs(e.t - local) <= 8]
            diagnostics = []
            begin = time.monotonic()
            if calibration:
                config = calibration[str(part_index)][hoop]
                box = tuple(config["box"])
                # Human mark selects a window only; predictions come from fresh pixel scan.
                kept = RimDetector().detect(video, rim=box, opening=config.get("opening"),
                                            start=max(0, local-10), end=min(part["duration"], local+10),
                                            verify=False, diagnostics_cb=diagnostics.append,
                                            source_part=part_index, hoop_id=hoop,
                                            cache_dir=args.out / "cache" / f"case_{case_index}_{hoop}")
                row["proposal_source"] = "fresh 20-second scan, independently calibrated geometry"
            else:
                kept = filter_candidates(video, events, box, part["duration"], ffmpeg.probe_dimensions(video),
                                         diagnostics_cb=diagnostics.append)
            row["hoops"].append({"hoop": hoop, "box": box, "cache_sha256": hashlib.sha256(cache_path.read_bytes()).hexdigest(),
                                 "elapsed_s": round(time.monotonic() - begin, 3),
                                 "events": [asdict(e) for e in kept], "diagnostics": diagnostics})
        if args.render:
            # Two frames/second, eight seconds; wide crop retains both hoops and approach.
            image = args.out / f"case_{case_index:02d}.jpg"
            subprocess.run([binary, "-ss", str(max(0, local - 4)), "-t", "8", "-i", str(video),
                            "-vf", "fps=2,crop=1000:440:350:140,scale=500:220,tile=4x4",
                            "-frames:v", "1", "-loglevel", "error", "-y", str(image)], check=True)
        (args.out / f"case_{case_index:02d}.json").write_text(json.dumps(row, indent=2) + "\n")
        report.append(row)
        summary = [(h["hoop"], [(round(e["t"] - local, 2), e["verification_status"],
                                round(e["crossing_t"] - local, 2) if e["crossing_t"] else None)
                               for e in h["events"]]) for h in row["hoops"]]
        print(f"case {case_index} mark {mark:.3f}: {summary}", flush=True)
    (args.out / "summary.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
