"""Tests for ffmpeg.save_frame — downscaled PNG at a timestamp."""
from pathlib import Path

from hoopclips import ffmpeg


def test_save_frame_produces_png(game_video: Path, tmp_path: Path) -> None:
    out = tmp_path / "f.png"
    ffmpeg.save_frame(game_video, t=0.5, width=320, out=out)
    assert out.exists(), "output file was not created"
    assert out.stat().st_size > 0, "output file is empty"
    assert out.read_bytes()[:4] == b"\x89PNG", "output is not a PNG file"
