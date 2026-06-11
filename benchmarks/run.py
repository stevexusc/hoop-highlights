#!/usr/bin/env python3
"""hoopclips benchmark — measurable before/after for any pipeline change.

Three suites (stdlib only, ffmpeg required):
  accuracy   synthetic burst video with known event times → precision/recall/F1 + wall
  players    synthetic two-box video → roster correct? rank verdicts correct? + wall
  real       demo/game_long.mp4 → detect cold/cached, players, rank, cut timings + counts
             (skipped with a note when the file is absent)

Each run appends one row to benchmarks/RESULTS.md and writes the full detail to
benchmarks/results/<utc>-<sha>.json, so any future change is comparable.

Usage: python benchmarks/run.py [--skip-real]
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from hoopclips import pipeline  # noqa: E402
from hoopclips.events import CandidateEvent, load_events, save_events  # noqa: E402

REAL_VIDEO = ROOT / "demo" / "game_long.mp4"
REAL_SEGMENT_SECONDS = 60.0  # exercise segmentation: ~7 segments on the 6.9 min demo file
REAL_CUT_CAP = 3  # cut timing is per-clip; 3 clips give the rate without minutes of encode
MATCH_TOLERANCE = 1.0


def timed(fn) -> tuple[float, float, object]:
    """Run fn() → (wall seconds, child cpu seconds, result). Child CPU covers ffmpeg."""
    before = os.times()
    wall_start = time.perf_counter()
    result = fn()
    wall = time.perf_counter() - wall_start
    after = os.times()
    cpu = (after.children_user - before.children_user) + (
        after.children_system - before.children_system
    )
    return round(wall, 2), round(cpu, 2), result


def quiet(fn):
    """Run fn() with its stdout captured (pipeline functions print progress)."""
    def wrapper():
        with contextlib.redirect_stdout(io.StringIO()):
            return fn()
    return wrapper


def make_burst_video(path: Path) -> list[float]:
    """20 s synthetic game: quiet except bursts at ~5.5 s and ~14.5 s (the truth set)."""
    envelope = "if(between(t,5,6)+between(t,14,15),1.0,0.02)"
    subprocess.run(
        [
            "ffmpeg",
            "-f", "lavfi", "-i", "testsrc=duration=20:size=320x240:rate=10",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=20",
            "-af", f"volume='{envelope}':eval=frame",
            "-shortest", "-c:v", "libx264", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-loglevel", "error", "-y", str(path),
        ],
        check=True,
    )
    return [5.5, 14.5]


def make_halftime_video(path: Path) -> None:
    """20 s: dark-green court, blue box all game, red box only until t=10."""
    filter_complex = (
        "color=c=0x2e5d3a:s=320x240:r=10:d=20 [bg];"
        "color=c=0xcc2222:s=48x100:r=10:d=20 [red];"
        "color=0x2255cc:s=44x80:r=10:d=20 [blue];"
        "[bg][red] overlay=x='30+11*t':y=30:enable='lt(t,10)' [mid];"
        "[mid][blue] overlay=x='250-11*t':y=150 [out]"
    )
    subprocess.run(
        [
            "ffmpeg", "-filter_complex", filter_complex, "-map", "[out]",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-loglevel", "error", "-y", str(path),
        ],
        check=True,
    )


def bench_accuracy(tmp: Path) -> dict:
    video = tmp / "bursts.mp4"
    truth = make_burst_video(video)
    workdir = tmp / "accuracy_out"
    wall, cpu, events = timed(quiet(lambda: pipeline.detect(video, "audio", workdir)))
    detected = [e.t for e in events]
    matched_truth = {
        t for t in truth if any(abs(d - t) <= MATCH_TOLERANCE for d in detected)
    }
    tp = sum(1 for d in detected if any(abs(d - t) <= MATCH_TOLERANCE for t in truth))
    fp = len(detected) - tp
    fn = len(truth) - len(matched_truth)
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "truth": truth, "detected": [round(d, 2) for d in detected],
        "precision": round(precision, 3), "recall": round(recall, 3), "f1": round(f1, 3),
        "wall_s": wall, "cpu_s": cpu,
    }


def bench_players(tmp: Path) -> dict:
    video = tmp / "halftime.mp4"
    make_halftime_video(video)
    workdir = tmp / "players_out"
    workdir.mkdir()
    save_events(
        [CandidateEvent(t=4.0, source="stub"), CandidateEvent(t=16.0, source="stub")],
        workdir / "candidates.json",
    )
    scan_wall, scan_cpu, roster = timed(quiet(lambda: pipeline.players_scan(video, workdir)))
    colors = sorted(p["color"] for p in roster["players"])
    quiet(lambda: pipeline.pick(workdir, "red"))()
    rank_wall, rank_cpu, ranking = timed(quiet(lambda: pipeline.rank(video, workdir)))
    verdicts = {e["index"]: e["verdict"] for e in ranking["events"]}
    correct = colors == ["blue", "red"] and verdicts == {1: "likely", 2: "unlikely"}
    return {
        "roster_colors": colors, "verdicts": verdicts, "correct": correct,
        "scan_wall_s": scan_wall, "scan_cpu_s": scan_cpu,
        "rank_wall_s": rank_wall, "rank_cpu_s": rank_cpu,
    }


def bench_real(tmp: Path) -> dict:
    if not REAL_VIDEO.exists():
        return {"skipped": f"{REAL_VIDEO} not present"}
    workdir = tmp / "real_out"
    detect_args = dict(segment_seconds=REAL_SEGMENT_SECONDS)
    cold_wall, cold_cpu, events = timed(
        quiet(lambda: pipeline.detect(REAL_VIDEO, "audio", workdir, **detect_args))
    )
    cached_wall, cached_cpu, _ = timed(
        quiet(lambda: pipeline.detect(REAL_VIDEO, "audio", workdir, **detect_args))
    )
    scan_wall, scan_cpu, roster = timed(
        quiet(lambda: pipeline.players_scan(REAL_VIDEO, workdir))
    )
    quiet(lambda: pipeline.pick(workdir, roster["players"][0]["id"]))()
    rank_wall, rank_cpu, ranking = timed(quiet(lambda: pipeline.rank(REAL_VIDEO, workdir)))
    verdict_counts: dict[str, int] = {}
    for entry in ranking["events"]:
        verdict_counts[entry["verdict"]] = verdict_counts.get(entry["verdict"], 0) + 1

    # cut timing: first REAL_CUT_CAP candidates only (cut cost is per clip — this gives
    # the per-clip rate without minutes of 1080p encode). The cap is recorded, not hidden.
    capped = load_events(workdir / "candidates.json")[:REAL_CUT_CAP]
    cut_dir = tmp / "real_cut"
    save_events(capped, cut_dir / "candidates.json")
    cut_wall, cut_cpu, clips = timed(quiet(lambda: pipeline.cut(REAL_VIDEO, cut_dir)))
    return {
        "video": str(REAL_VIDEO), "size_bytes": REAL_VIDEO.stat().st_size,
        "segment_seconds": REAL_SEGMENT_SECONDS,
        "detect_cold": {"wall_s": cold_wall, "cpu_s": cold_cpu, "events": len(events)},
        "detect_cached": {"wall_s": cached_wall, "cpu_s": cached_cpu},
        "players": {"wall_s": scan_wall, "cpu_s": scan_cpu,
                    "roster": [(p["id"], p["color"]) for p in roster["players"]]},
        "rank": {"wall_s": rank_wall, "cpu_s": rank_cpu, "verdicts": verdict_counts},
        "cut": {"wall_s": cut_wall, "cpu_s": cut_cpu, "clips": len(clips),
                "cap": REAL_CUT_CAP},
    }


def git_sha() -> str:
    proc = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True
    )
    return proc.stdout.strip() or "unknown"


def append_results(payload: dict) -> Path:
    results_dir = ROOT / "benchmarks" / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    stamp = payload["when_utc"].replace(":", "").replace("-", "")
    json_path = results_dir / f"{stamp}-{payload['git']}.json"
    json_path.write_text(json.dumps(payload, indent=2) + "\n")

    acc, ply, real = payload["accuracy"], payload["players"], payload["real"]
    if real.get("skipped"):
        real_cells = ["–"] * 5
        note = real["skipped"]
    else:
        real_cells = [
            f"{real['detect_cold']['wall_s']} s / {real['detect_cold']['events']} ev",
            f"{real['detect_cached']['wall_s']} s",
            f"{real['players']['wall_s']} s / {len(real['players']['roster'])} colors",
            f"{real['rank']['wall_s']} s",
            f"{real['cut']['wall_s']} s / {real['cut']['clips']} clips",
        ]
        note = ""
    row = (
        f"| {payload['when_utc']} | {payload['git']} "
        f"| {acc['precision']}/{acc['recall']}/{acc['f1']} | {acc['wall_s']} s "
        f"| {'yes' if ply['correct'] else 'NO'} "
        f"| {' | '.join(real_cells)} | {note} |\n"
    )
    md_path = ROOT / "benchmarks" / "RESULTS.md"
    md_path.write_text(md_path.read_text() + row)
    return json_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-real", action="store_true",
                        help="skip the demo/game_long.mp4 suite")
    args = parser.parse_args()
    if not shutil.which("ffmpeg"):
        print("ffmpeg required for benchmarks", file=sys.stderr)
        return 2

    payload = {
        "when_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "git": git_sha(),
    }
    with tempfile.TemporaryDirectory(prefix="hoopclips-bench-") as tmp_name:
        tmp = Path(tmp_name)
        print("accuracy suite (synthetic bursts)...")
        payload["accuracy"] = bench_accuracy(tmp)
        print(f"  P/R/F1 {payload['accuracy']['precision']}/{payload['accuracy']['recall']}"
              f"/{payload['accuracy']['f1']}  detect {payload['accuracy']['wall_s']} s")
        print("players suite (synthetic two-box)...")
        payload["players"] = bench_players(tmp)
        print(f"  roster {payload['players']['roster_colors']}  "
              f"verdicts {payload['players']['verdicts']}  "
              f"correct={payload['players']['correct']}")
        print("real-video suite (demo/game_long.mp4)...")
        payload["real"] = (
            {"skipped": "--skip-real"} if args.skip_real else bench_real(tmp)
        )
        if payload["real"].get("skipped"):
            print(f"  skipped: {payload['real']['skipped']}")
        else:
            real = payload["real"]
            print(f"  detect cold {real['detect_cold']['wall_s']} s "
                  f"({real['detect_cold']['events']} events), "
                  f"cached {real['detect_cached']['wall_s']} s, "
                  f"players {real['players']['wall_s']} s, "
                  f"rank {real['rank']['wall_s']} s, "
                  f"cut {real['cut']['wall_s']} s ({real['cut']['clips']} clips)")

    json_path = append_results(payload)
    print(f"appended to benchmarks/RESULTS.md; detail: {json_path.relative_to(ROOT)}")
    ok = payload["players"].get("correct", False) and payload["accuracy"]["f1"] >= 0.99
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
