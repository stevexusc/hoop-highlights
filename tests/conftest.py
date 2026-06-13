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


def _two_box_video(tmp_path_factory, name: str, red_enable: str) -> Path:
    """20-second video: static dark-green court with two moving 'players' — a red box
    and a blue box. `red_enable` is an ffmpeg timeline expression controlling when the
    red player is on court (the blue player plays the whole game)."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not installed — required to generate the synthetic video fixture")
    path = tmp_path_factory.mktemp("video") / name
    filter_complex = (
        "color=c=0x2e5d3a:s=320x240:r=10:d=20 [bg];"
        "color=c=0xcc2222:s=48x100:r=10:d=20 [red];"
        "color=0x2255cc:s=44x80:r=10:d=20 [blue];"
        f"[bg][red] overlay=x='30+11*t':y=30:enable='{red_enable}' [mid];"
        "[mid][blue] overlay=x='250-11*t':y=150 [out]"
    )
    subprocess.run(
        [
            ffmpeg,
            "-filter_complex", filter_complex,
            "-map", "[out]",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-loglevel", "error", "-y", str(path),
        ],
        check=True,
    )
    return path


@pytest.fixture(scope="session")
def players_video(tmp_path_factory) -> Path:
    """Both 'players' move for the whole 20 seconds."""
    return _two_box_video(tmp_path_factory, "players.mp4", "1")


@pytest.fixture(scope="session")
def halftime_video(tmp_path_factory) -> Path:
    """The red player is only on court for the first 10 seconds."""
    return _two_box_video(tmp_path_factory, "halftime.mp4", "lt(t,10)")


@pytest.fixture(scope="session")
def ball_video(tmp_path_factory) -> Path:
    """20-second video: dark-green court, a red 'player' box, and a small fast orange
    'ball' that should be hinted as not-a-player."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not installed — required to generate the synthetic video fixture")
    path = tmp_path_factory.mktemp("video") / "ball.mp4"
    filter_complex = (
        "color=c=0x2e5d3a:s=320x240:r=10:d=20 [bg];"
        "color=c=0xcc2222:s=48x100:r=10:d=20 [red];"
        "color=c=0xe07020:s=12x12:r=10:d=20 [ball];"
        "[bg][red] overlay=x='30+11*t':y=30 [mid];"
        "[mid][ball] overlay=x='mod(20+45*t,300)':y='150+20*sin(t)' [out]"
    )
    subprocess.run(
        [
            ffmpeg,
            "-filter_complex", filter_complex,
            "-map", "[out]",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-loglevel", "error", "-y", str(path),
        ],
        check=True,
    )
    return path


@pytest.fixture(autouse=True)
def _redirect_dataset_env(tmp_path, monkeypatch):
    """Redirect $HOOPCLIPS_DATASET to a per-test temp dir so no test ever
    writes into the repo's working tree (even via the default dataset/ path)."""
    monkeypatch.setenv("HOOPCLIPS_DATASET", str(tmp_path / "_dataset"))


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
