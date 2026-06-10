"""Shared fixtures: synthetic game video, per-scenario context, in-process CLI runner."""
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def game_video(tmp_path_factory) -> Path:
    """A 12-second synthetic 'game' video (test pattern + tone). Skips if ffmpeg is absent."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not installed — required to generate the synthetic video fixture")
    path = tmp_path_factory.mktemp("video") / "game.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-f", "lavfi", "-i", "testsrc=duration=12:size=320x240:rate=10",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=12",
            "-shortest",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-loglevel", "error", "-y", str(path),
        ],
        check=True,
    )
    return path


@pytest.fixture(scope="session")
def burst_video(tmp_path_factory) -> Path:
    """20-second video whose audio is quiet except two loud bursts at ~5.5s and ~14.5s."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not installed — required to generate the synthetic video fixture")
    path = tmp_path_factory.mktemp("video") / "bursts.mp4"
    envelope = "if(between(t,5,6)+between(t,14,15),1.0,0.02)"
    subprocess.run(
        [
            ffmpeg,
            "-f", "lavfi", "-i", "testsrc=duration=20:size=320x240:rate=10",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=20",
            "-af", f"volume='{envelope}':eval=frame",
            "-shortest",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-loglevel", "error", "-y", str(path),
        ],
        check=True,
    )
    return path


@pytest.fixture
def ctx(tmp_path) -> dict:
    """Mutable per-scenario state shared between steps."""
    workdir = tmp_path / "out"
    workdir.mkdir()
    return {"workdir": workdir, "tmp": tmp_path, "results": {}, "last": None}


@pytest.fixture
def invoke(capsys):
    """Run the hoopclips CLI in-process; returns (exit_code, stdout, stderr)."""
    from hoopclips.cli import main

    def _invoke(argv: list[str]) -> tuple[int, str, str]:
        code = main([str(a) for a in argv])
        cap = capsys.readouterr()
        return code, cap.out, cap.err

    return _invoke
