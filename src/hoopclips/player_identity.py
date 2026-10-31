"""Local, review-first Primary-player appearance matching for macOS.

A profile keeps user-approved player crops and corrected hard negatives.  Future candidate
frames are matched locally with macOS Vision; low-margin results remain suggestions and are
never silently converted into scorer attribution.
"""
from __future__ import annotations

import json
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any

from hoopclips import ffmpeg


PROFILE_VERSION = 1
MATCH_VERSION = 1
PROFILE_FILENAME = "profile.json"
MATCH_FILENAME = "player_matches.json"
FRAME_WIDTH = 1280
# The make is registered when the ball reaches the rim. The shooter/release is normally
# visible 1–4 seconds earlier; sampling only t-1..t found players standing near the hoop.
FRAME_OFFSETS = (-3.5, -2.75, -2.0, -1.25)
MAX_POSITIVE_DISTANCE = 0.28
MIN_MARGIN = 0.025
MIN_DETECTION_CONFIDENCE = 0.4


class PlayerIdentityError(ValueError):
    """A profile or local matching operation is unavailable or invalid."""


def _copy_samples(paths: list[Path], directory: Path, prefix: str) -> list[str]:
    directory.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for index, source in enumerate(paths, start=1):
        source = Path(source)
        if not source.is_file():
            raise PlayerIdentityError(f"player sample not found: {source}")
        suffix = source.suffix.lower() if source.suffix else ".jpg"
        target = directory / f"{prefix}-{index:03d}{suffix}"
        if source.resolve() != target.resolve():
            shutil.copy2(source, target)
        copied.append(target.name)
    return copied


def create_profile(
    profile_dir: Path,
    name: str,
    references: list[Path],
    *,
    hard_negatives: list[Path] | None = None,
) -> dict[str, Any]:
    """Create/replace one reusable local profile from reviewed crop images."""
    profile_dir = Path(profile_dir)
    clean_name = " ".join(str(name).split())
    if not clean_name:
        raise PlayerIdentityError("player profile name is required")
    if not references:
        raise PlayerIdentityError("at least one approved player crop is required")
    ref_names = _copy_samples(list(references), profile_dir / "references", "positive")
    negative_names = _copy_samples(
        list(hard_negatives or []), profile_dir / "hard-negatives", "negative"
    )
    payload = {
        "version": PROFILE_VERSION,
        "id": "p01",
        "name": clean_name,
        "mode": "learning",
        "automatic_eligible": False,
        "references": [f"references/{name}" for name in ref_names],
        "hard_negatives": [f"hard-negatives/{name}" for name in negative_names],
        "matcher": "macos-vision-featureprint+color+hard-negatives-v1",
        "note": (
            "Review-first local appearance profile. Suggestions need confirmation; "
            "they never imply scorer attribution."
        ),
    }
    profile_dir.mkdir(parents=True, exist_ok=True)
    (profile_dir / PROFILE_FILENAME).write_text(json.dumps(payload, indent=2) + "\n")
    return payload


def load_profile(profile_dir: Path) -> dict[str, Any]:
    profile_dir = Path(profile_dir)
    path = profile_dir / PROFILE_FILENAME
    try:
        payload = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise PlayerIdentityError(f"could not read player profile: {path}") from exc
    if payload.get("version") != PROFILE_VERSION:
        raise PlayerIdentityError(f"unsupported player profile version in {path}")
    references = payload.get("references")
    negatives = payload.get("hard_negatives", [])
    if not isinstance(references, list) or not references:
        raise PlayerIdentityError(f"player profile has no reference crops: {path}")
    if not isinstance(negatives, list):
        raise PlayerIdentityError(f"bad hard_negatives in player profile: {path}")
    for relative in [*references, *negatives]:
        sample = profile_dir / str(relative)
        if not sample.is_file():
            raise PlayerIdentityError(f"player profile sample not found: {sample}")
    return payload


def _helper_source() -> Path:
    return Path(__file__).with_name("macos_vision_player.swift")


def _helper_binary(profile_dir: Path) -> Path:
    if platform.system() != "Darwin":
        raise PlayerIdentityError("local player matching currently requires macOS Vision")
    source = _helper_source()
    cache = Path(profile_dir) / ".cache"
    binary = cache / "macos_vision_player"
    if binary.exists() and binary.stat().st_mtime >= source.stat().st_mtime:
        return binary
    compiler = shutil.which("xcrun")
    if compiler is None:
        raise PlayerIdentityError("xcrun not found — install Apple command-line developer tools")
    cache.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            compiler, "swiftc", "-module-cache-path", str(cache / "swift-modules"),
            str(source), "-o", str(binary),
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        detail = proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else "unknown error"
        raise PlayerIdentityError(f"could not build local Vision helper: {detail}")
    return binary


def match_image(profile_dir: Path, image: Path) -> list[dict[str, Any]]:
    """Return ranked detected-person candidates for one image."""
    profile_dir, image = Path(profile_dir), Path(image)
    profile = load_profile(profile_dir)
    if not image.is_file():
        raise PlayerIdentityError(f"candidate frame not found: {image}")
    references = [profile_dir / path for path in profile["references"]]
    negatives = [profile_dir / path for path in profile.get("hard_negatives", [])]
    argv = [str(_helper_binary(profile_dir)), "match", str(image), *map(str, references)]
    if negatives:
        argv += ["--negative", *map(str, negatives)]
    proc = subprocess.run(argv, capture_output=True, text=True)
    if proc.returncode != 0:
        detail = proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else "unknown error"
        raise PlayerIdentityError(f"local player match failed: {detail}")
    try:
        matches = json.loads(proc.stdout)["matches"]
    except (ValueError, KeyError, TypeError) as exc:
        raise PlayerIdentityError("local player matcher returned invalid output") from exc
    return matches if isinstance(matches, list) else []


def assess(matches: list[dict[str, Any]]) -> dict[str, Any]:
    """Convert a ranking into a conservative, reviewable suggestion."""
    if not matches:
        return {"verdict": "not_found", "best": None, "margin": 0.0}
    best = matches[0]
    best_box = best.get("box", {})
    best_center = float(best_box.get("x", 0)) + float(best_box.get("w", 0)) / 2
    # Sliding-window recovery intentionally emits several overlapping boxes for one
    # occluded person.  Confidence must compare with a different person, not another
    # crop of the same person a few pixels wider.
    rival = next(
        (
            match for match in matches[1:]
            if abs(
                (float(match.get("box", {}).get("x", 0))
                 + float(match.get("box", {}).get("w", 0)) / 2)
                - best_center
            ) >= 1.15 * max(
                float(best_box.get("w", 1)),
                float(match.get("box", {}).get("w", 1)),
            )
        ),
        None,
    )
    second_score = float(rival["distance"]) if rival is not None else 1.0
    margin = second_score - float(best["distance"])
    confident = (
        float(best.get("positiveDistance", 1.0)) <= MAX_POSITIVE_DISTANCE
        and float(best.get("box", {}).get("confidence", 0.0)) >= MIN_DETECTION_CONFIDENCE
        and margin >= MIN_MARGIN
    )
    return {
        "verdict": "confident" if confident else "needs_review",
        "best": best,
        "margin": round(margin, 6),
    }


def _draw_red_box(image: Path, box: dict[str, Any], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    x, y, w, h = (int(box[key]) for key in ("x", "y", "w", "h"))
    proc = subprocess.run(
        [
            ffmpeg.ffmpeg_path(), "-i", str(image), "-vf",
            f"drawbox=x={x}:y={y}:w={w}:h={h}:color=red@1:t=8",
            "-frames:v", "1", "-loglevel", "error", "-y", str(out),
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise PlayerIdentityError(f"could not render player suggestion: {proc.stderr[-200:]}")


def suggest_for_clips(video: Path, workdir: Path, profile_dir: Path, *, progress_cb=None) -> dict[str, Any]:
    """Match a profile near every event in clips.json and render red-box suggestions."""
    video, workdir, profile_dir = Path(video), Path(workdir), Path(profile_dir)
    if not video.is_file():
        raise PlayerIdentityError(f"video not found: {video}")
    clips_path = workdir / "clips.json"
    try:
        clips = json.loads(clips_path.read_text())["clips"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise PlayerIdentityError(f"could not read clip events: {clips_path}") from exc
    profile = load_profile(profile_dir)
    frames_dir = workdir / "player_matches" / "frames"
    tagged_dir = workdir / "player_matches" / "tagged"
    duration = ffmpeg.probe_duration(video)
    results: list[dict[str, Any]] = []
    report = progress_cb or (lambda *_: None)
    report("appearance", 0.0)
    for clip in clips:
        index = int(clip["index"])
        event_time = float(clip["t"])
        anchor_time = float(clip.get("anchor_t", event_time))
        samples: list[dict[str, Any]] = []
        for offset in FRAME_OFFSETS:
            frame_time = min(max(float(clip.get("start", 0.0)), anchor_time + offset),
                             min(float(clip.get("end", duration)), duration) - 0.05)
            frame = frames_dir / f"clip_{index:03d}_{frame_time:.1f}.jpg"
            ffmpeg.save_frame(video, frame_time, FRAME_WIDTH, frame)
            ranking = match_image(profile_dir, frame)
            assessment = assess(ranking)
            samples.append({
                "frame_time": frame_time,
                "frame": str(frame.relative_to(workdir)),
                "ranking": ranking[:5],
                **assessment,
            })
            report("appearance", (len(results) + len(samples) / len(FRAME_OFFSETS)) / max(1, len(clips)))
        samples.sort(
            key=lambda row: (
                row["verdict"] != "confident",
                float(row["best"]["distance"]) if row["best"] else 99.0,
                -float(row["margin"]),
            )
        )
        chosen = samples[0]
        tagged: str | None = None
        if chosen["best"]:
            tagged_path = tagged_dir / f"clip_{index:03d}_player1.jpg"
            _draw_red_box(workdir / chosen["frame"], chosen["best"]["box"], tagged_path)
            tagged = str(tagged_path.relative_to(workdir))
        results.append({
            "index": index,
            "event_time": event_time,
            "verdict": chosen["verdict"],
            "margin": chosen["margin"],
            "frame_time": chosen["frame_time"],
            "tagged": tagged,
            "best": chosen["best"],
            "samples": samples,
        })
    payload = {
        "version": MATCH_VERSION,
        "profile": {"id": profile["id"], "name": profile["name"]},
        "video": video.name,
        "automatic_eligible": bool(profile.get("automatic_eligible", False)),
        "clips": results,
    }
    out = workdir / MATCH_FILENAME
    out.write_text(json.dumps(payload, indent=2) + "\n")
    report("appearance", 1.0)
    return payload
