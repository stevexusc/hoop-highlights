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


def _split_video(source: Path, out_dir: Path, at: float, second_size: str | None = None) -> list[Path]:
    """Re-encode-split `source` at `at` seconds into two sequential parts with identical
    encoder settings — the phone-split shape (each segment independently encoded, same
    parameters, no overlap). `second_size` re-encodes the second part at a different
    resolution to provoke the mismatched-encodings merge fallback."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not installed — required to generate the synthetic video fixture")
    encode = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac"]
    part1 = out_dir / "part1.mp4"
    part2 = out_dir / "part2.mp4"
    subprocess.run(
        [ffmpeg, "-i", str(source), "-t", f"{at:g}", *encode,
         "-loglevel", "error", "-y", str(part1)],
        check=True,
    )
    second_scale = ["-vf", f"scale={second_size}"] if second_size else []
    subprocess.run(
        [ffmpeg, "-ss", f"{at:g}", "-i", str(source), *second_scale, *encode,
         "-loglevel", "error", "-y", str(part2)],
        check=True,
    )
    return [part1, part2]


@pytest.fixture(scope="session")
def burst_video_parts(tmp_path_factory, burst_video) -> list[Path]:
    """The 20-second burst video split at 10 s into two matching sequential parts —
    the burst at ~14.5 s lives entirely in part 2."""
    return _split_video(burst_video, tmp_path_factory.mktemp("parts"), at=10.0)


@pytest.fixture(scope="session")
def burst_video_parts_mismatched(tmp_path_factory, burst_video) -> list[Path]:
    """Split parts whose second part has a different resolution — stream-copy concat
    would be invalid, forcing the re-encode merge fallback."""
    return _split_video(
        burst_video, tmp_path_factory.mktemp("parts_mismatched"), at=10.0,
        second_size="480:360",
    )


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


def _rim_video(tmp_path_factory, name: str, drops: bool) -> Path:
    """20-second fixed-camera 'rim' fixture: dark-green court, a ball-colored box
    roaming along the floor (orange motion that must NOT trigger the rim detector),
    and — when `drops` — two passes where the ball falls straight through the rim
    region at x 150–190 / y 70–106: in the region ~6.0–6.4 s and ~15.0–15.4 s.

    The ball color 0xc86428 (r200 g100 b40) sits inside the real-ball histogram from
    the IDEA-001 frame audit (r 128–220, r > g > b, r − b ≥ 50)."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not installed — required to generate the synthetic video fixture")
    path = tmp_path_factory.mktemp("video") / name
    inputs = [
        "color=c=0x2e5d3a:s=320x240:r=10:d=20 [bg]",
        "color=c=0xc86428:s=12x12:r=10:d=20 [roam]",
    ]
    chains = []
    if drops:
        inputs += [
            "color=c=0xc86428:s=12x12:r=10:d=20 [drop1]",
            "color=c=0xc86428:s=12x12:r=10:d=20 [drop2]",
        ]
        chains += [
            "[bg][roam] overlay=x='mod(20+45*t,300)':y=200 [m1]",
            "[m1][drop1] overlay=x=164:y='(t-5.5)*120':enable='between(t,5.5,7.0)' [m2]",
            "[m2][drop2] overlay=x=164:y='(t-14.5)*120':enable='between(t,14.5,16.0)' [out]",
        ]
    else:
        chains += ["[bg][roam] overlay=x='mod(20+45*t,300)':y=200 [out]"]
    filter_complex = ";".join(inputs + chains)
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
def rim_fixture_spec() -> str:
    """The rim region of the rim fixtures, as a --rim x,y,w,h spec."""
    return "150,70,40,36"


@pytest.fixture(scope="session")
def rim_make_video(tmp_path_factory) -> Path:
    """Ball drops through the rim region around 6.2 s and 15.2 s."""
    return _rim_video(tmp_path_factory, "rim_makes.mp4", drops=True)


@pytest.fixture(scope="session")
def rim_miss_video(tmp_path_factory) -> Path:
    """The roaming ball never enters the rim region."""
    return _rim_video(tmp_path_factory, "rim_misses.mp4", drops=False)


@pytest.fixture(autouse=True)
def _no_real_local_vlm(monkeypatch):
    """Tests never reach a real local VLM runtime (the suite must be green with or
    without Ollama running): the endpoint defaults to an unused port; scenarios that
    want a runtime point this at a scripted in-process server instead."""
    monkeypatch.setenv("HOOPCLIPS_OLLAMA_URL", "http://127.0.0.1:9")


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
