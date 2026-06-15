"""Environment doctor + disk-space preflights for write-heavy stages.

`hoopclips doctor` is the first thing to run on a new machine: a read-only report of
everything a first run needs — ffmpeg/ffprobe presence and versions (respecting the
HOOPCLIPS_FFMPEG/HOOPCLIPS_FFPROBE overrides) and free disk space where clips will be
written — one actionable line per failing check, exit 0 healthy / exit 2 otherwise.
It never writes, never touches the network.

The same module owns check_free_space(), the preflight merge/cut/assemble run before
encoding starts — "your disk is nearly full" should be a clear refusal up front, not a
cryptic mid-encode ffmpeg crash.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from hoopclips import ffmpeg
from hoopclips.detectors import local_vlm

# doctor fails below this: a real game video needs a few GB of working room
MIN_DOCTOR_FREE_BYTES = 2 * 1024**3
# write-heavy stages refuse to start below this floor, whatever their own estimate
MIN_WORK_FREE_BYTES = 200 * 1024**2

_INSTALL_HINT = "brew install ffmpeg  (or apt install ffmpeg / winget install ffmpeg)"


class DiskSpaceError(ValueError):
    """Not enough free disk space for a write-heavy stage (expected error → exit 2)."""


def _free_bytes(path: Path) -> int:
    """Free bytes at `path` — module-level seam so tests can simulate a full disk."""
    return shutil.disk_usage(path).free


def _nearest_existing(path: Path) -> Path:
    """disk_usage needs an existing path; the workdir may not be created yet."""
    path = Path(path).resolve()
    for candidate in (path, *path.parents):
        if candidate.exists():
            return candidate
    return Path(".")


def check_free_space(path: Path, needed_bytes: int, doing: str) -> None:
    """Refuse a write-heavy stage when free space at `path` is below
    max(needed_bytes, MIN_WORK_FREE_BYTES). Raises DiskSpaceError (→ exit 2)."""
    required = max(int(needed_bytes), MIN_WORK_FREE_BYTES)
    free = _free_bytes(_nearest_existing(Path(path)))
    if free < required:
        raise DiskSpaceError(
            f"not enough disk space for {doing}: about {required / 1024**3:.1f} GB needed "
            f"but only {free / 1024**3:.1f} GB is free at {path} — free up space or point "
            f"--workdir/--out at a drive with room"
        )


def _binary_report(name: str, resolver) -> tuple[bool, str]:
    """(ok, one-line detail) for one ffmpeg/ffprobe check."""
    try:
        binary = resolver()
    except ffmpeg.FFmpegError as exc:
        return False, str(exc)
    try:
        proc = subprocess.run([binary, "-version"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"{name} found at {binary} but could not run: {exc}"
    first_line = proc.stdout.strip().splitlines()[0] if proc.stdout.strip() else ""
    if proc.returncode != 0 or not first_line:
        return False, (f"{name} found at {binary} but '-version' failed — "
                       f"reinstall it ({_INSTALL_HINT})")
    words = first_line.split()
    version = words[2] if len(words) > 2 and words[1] == "version" else first_line
    return True, f"version {version} at {binary}"


def _optional_reports() -> list[tuple[str, bool, str]]:
    """(name, present, one-line detail) for OPTIONAL deps that unlock extra detectors.

    These never affect the exit code — they only tell the user which extra capabilities
    are wired up right now. Absent is a normal, fully-supported state (the manual + rim
    detectors run with nothing but ffmpeg).
    """
    if local_vlm.probe():
        vlm = (True, f"runtime listening at {local_vlm.base_url()} "
                     f"(model {local_vlm.model_name()}) — rim verify pass enabled")
    else:
        vlm = (False, f"no local runtime at {local_vlm.base_url()} — the rim detector's "
                      f"offline verify pass is skipped (install Ollama + a vision model, "
                      f"or set HOOPCLIPS_OLLAMA_URL)")

    if os.environ.get("GEMINI_API_KEY"):
        gem = (True, "GEMINI_API_KEY set — the gemini detector/verify can run "
                     "(use a PAID-tier key for youth footage)")
    else:
        gem = (False, "GEMINI_API_KEY not set — the cloud gemini detector/verify is "
                      "unavailable (offline alternatives: manual or rim detector)")

    return [("ollama-vlm", *vlm), ("gemini-key", *gem)]


def run(workdir: Path | None = None) -> int:
    """Read-only environment report. Returns the CLI exit code: 0 healthy, 2 otherwise.

    Required checks (ffmpeg/ffprobe/disk) gate the exit code. Optional deps (a local
    Ollama VLM, GEMINI_API_KEY) are reported for visibility only — never fail the run.
    """
    target = Path(workdir) if workdir is not None else Path.cwd()
    checks: list[tuple[str, bool, str]] = [
        ("ffmpeg", *_binary_report("ffmpeg", ffmpeg.ffmpeg_path)),
        ("ffprobe", *_binary_report("ffprobe", ffmpeg.ffprobe_path)),
    ]
    free = _free_bytes(_nearest_existing(target))
    if free >= MIN_DOCTOR_FREE_BYTES:
        checks.append(("disk", True, f"{free / 1024**3:.1f} GB free at {target}"))
    else:
        checks.append(("disk", False,
                       f"only {free / 1024**3:.1f} GB free at {target} — a game video needs "
                       f"a few GB of working room; free up space or use a --workdir on a "
                       f"drive with room"))

    print("hoopclips doctor")
    failed = [name for name, ok, _ in checks if not ok]
    for name, ok, detail in checks:
        print(f"  {'ok  ' if ok else 'FAIL'}  {name:<8} {detail}")

    print("optional (extra detectors — never required):")
    for name, present, detail in _optional_reports():
        print(f"  {'on  ' if present else 'off '}  {name:<10} {detail}")

    if failed:
        print(f"{len(failed)} check(s) failed ({', '.join(failed)}) — fix the FAIL line(s) "
              f"above, then re-run 'hoopclips doctor'")
        return 2
    print("all checks passed — ready to go: "
          "hoopclips run --video game.mp4 --detector manual --workdir game1/")
    return 0
